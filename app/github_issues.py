"""GitHub Issues integration for /report command.

Creates GitHub issues automatically when users submit reports via Discord.
Tokens are read from the environment (set in the systemd service on EC2),
selected by repository owner:

- GITHUB_TOKEN_CL: fine-grained PAT for Chameleon-Labs-LLC repos
- GITHUB_TOKEN_PE: fine-grained PAT for personal (lelandg) repos
- GITHUB_TOKEN: legacy fallback if a per-owner token is not set
"""

import asyncio
import os
import re
import aiohttp
import logging
from typing import Literal, Optional
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

# Report filing runs under a lock (see BBSBot._file_decided_report), so the
# requests it makes, creating an issue and checking a repository's
# visibility, are bounded well below that lock's 60-second limit.
GITHUB_REQUEST_TIMEOUT_S = 25.0

# Repo owners served by the org token; every other owner uses the personal token
ORG_OWNERS = {"chameleon-labs-llc"}


# GitHub code-search qualifiers that only narrow a search within the
# repository it is scoped to, so a user may type them (see
# literal_search_terms). Scope qualifiers (repo:, org:, user:, ...) are not
# here: several of them widen a search instead of narrowing it.
NARROWING_CODE_QUALIFIERS = frozenset(
    {"in", "path", "language", "filename", "extension", "size", "fork"}
)

# One search token: a qualifier with a quoted value, a quoted phrase, or a
# bare word (which may hold a stray quote: it is cleaned below).
_SEARCH_TOKEN = re.compile(r'(-?[A-Za-z_]+):"([^"]*)"|"([^"]*)"|(\S+)')
# An allowed qualifier is kept only when its whole value is plain: no
# second qualifier, group, quote or escape can ride behind it.
_PLAIN_QUALIFIER = re.compile(r'^(-?)([A-Za-z_]+):([^\s"():\\]+)$')
_SEARCH_OPERATORS = {"AND", "OR", "NOT"}


def _plain_search_text(text: str) -> str:
    """``text`` without the characters that end or escape a quoted term."""
    return " ".join(text.replace('"', " ").replace("\\", " ").split())


def literal_search_terms(query: str, allowed: frozenset = frozenset()) -> str:
    """A user's search text, safe to put before the bot's own ``repo:``
    qualifier in a GitHub search ``q``.

    GitHub reads ``key:value`` words as qualifiers, and AND/OR/NOT and
    parentheses as operators. Several ``repo:`` (or ``org:``/``user:``)
    qualifiers widen a search, and an operator can join or negate the bot's
    own ``repo:``, so raw user text could search other repositories with the
    bot's token. Here every token becomes literal quoted text except plain
    words and a qualifier whose key is in ``allowed`` and whose value is
    plain. Quoted phrases stay phrases, with quotes and backslashes removed
    from inside them so none can end a quote early.
    """
    terms = []
    for match in _SEARCH_TOKEN.finditer(query or ""):
        key, key_value, phrase, word = match.groups()
        if key is not None:
            value = _plain_search_text(key_value)
            if key.lstrip("-").lower() in allowed and value:
                terms.append(f'{key}:"{value}"')
            elif value or key:
                terms.append(f'"{_plain_search_text(f"{key}:{value}")}"')
            continue
        if phrase is not None:
            text = _plain_search_text(phrase)
            if text:
                terms.append(f'"{text}"')
            continue
        plain = _PLAIN_QUALIFIER.match(word)
        if plain and plain.group(2).lower() in allowed:
            terms.append(word)
            continue
        # Removing a quote or backslash can split one token into several
        # words (needle\NOT -> needle NOT): each is checked on its own.
        for part in _plain_search_text(word).split():
            if part.upper() in _SEARCH_OPERATORS or any(c in part for c in ":()"):
                part = f'"{part}"'
            terms.append(part)
    return " ".join(terms)


def resolve_github_token(repo: Optional[str]) -> Optional[str]:
    """Pick the GitHub token for a repo based on its owner.

    Fine-grained PATs cannot span two resource owners, so org repos use
    GITHUB_TOKEN_CL and personal repos use GITHUB_TOKEN_PE. GITHUB_TOKEN
    remains a fallback for either.
    """
    owner = (repo or "").split("/")[0].strip().lower()
    if not owner:
        return os.getenv("GITHUB_TOKEN")
    env_key = "GITHUB_TOKEN_CL" if owner in ORG_OWNERS else "GITHUB_TOKEN_PE"
    return os.getenv(env_key) or os.getenv("GITHUB_TOKEN")

# Map report categories to GitHub labels
CATEGORY_TO_LABEL = {
    "error": "bug",
    "suggestion": "enhancement",
    "other": "question",
}

# Labels excluded from user selection (internal/workflow labels)
EXCLUDED_LABELS = {
    "good first issue", "needs-info", "from-discord",
    "help wanted", "wontfix", "test", "duplicate", "invalid",
}

# User-selectable labels with descriptions
USER_LABELS = {
    "bug": "Something isn't working",
    "enhancement": "New feature or request",
    "documentation": "Improvements or additions to documentation",
    "question": "This doesn't seem right",
    "P0: Critical": "Broken in prod, data loss, security — fix immediately",
    "P1: High": "Must do this sprint/week",
    "P2: Medium": "Important but not urgent",
    "P3: Low": "Nice to have, backlog",
    "security": "Security-sensitive report",
}

# Priority aliases: shorthand -> full label name (case-insensitive lookup)
PRIORITY_ALIASES = {
    "p0": "P0: Critical", "critical": "P0: Critical",
    "p1": "P1: High",     "high": "P1: High",
    "p2": "P2: Medium",   "medium": "P2: Medium",
    "p3": "P3: Low",      "low": "P3: Low",
}


# "low priority", "priority: high", "priority P2": a priority in words.
_PRIORITY_PHRASE = re.compile(r"(?:priority\s*[:=-]?\s*)?(\w+)(?:\s*-\s*priority|\s+priority)?")


def resolve_label(text: object) -> str | None:
    """Resolve a label name or priority alias to the canonical label name.
    Returns None if not a valid user-selectable label."""
    lower = " ".join(str(text or "").lower().split())
    # Check priority aliases first, alone or in a phrase ("low priority")
    if lower in PRIORITY_ALIASES:
        return PRIORITY_ALIASES[lower]
    phrase = _PRIORITY_PHRASE.fullmatch(lower)
    if phrase and lower != phrase.group(1) and phrase.group(1) in PRIORITY_ALIASES:
        return PRIORITY_ALIASES[phrase.group(1)]
    # Check exact match against user labels (case-insensitive)
    for label in USER_LABELS:
        if label.lower() == lower:
            return label
    return None


def resolve_labels(labels) -> list[str]:
    """The user-selectable labels among ``labels``, canonical and in order,
    without repeats. Anything else (an internal label such as ``test``, a
    label that does not exist) is left out, so a report can never create or
    apply one."""
    # The model may send one label as a bare string ("security"): that is
    # one label, not a list of characters. Anything else that is not a
    # list or tuple carries no label.
    if isinstance(labels, str):
        labels = [labels]
    elif not isinstance(labels, (list, tuple)):
        if labels is not None:
            logger.info("Report labels left out (not a list): %s", type(labels).__name__)
        labels = []
    out: list[str] = []
    dropped: list[str] = []
    for item in labels:
        label = resolve_label(item) if isinstance(item, str) else None
        if label is None:
            dropped.append(str(item)[:40])
        elif label not in out:
            out.append(label)
    if dropped:
        # So "my label wasn't applied" can be traced.
        logger.info("Report labels left out (not user-selectable): %s%s",
                    dropped[:10], f" and {len(dropped) - 10} more" if len(dropped) > 10 else "")
    return out


def label_choices_text() -> str:
    """One line naming the labels a report can carry, for the model."""
    names = ", ".join(USER_LABELS)
    return (
        f"Allowed labels: {names}. Priority in codes or words: P0 = critical, "
        "P1 = high, P2 = medium, P3 = low (\"low priority\" = P3). Anything "
        "else is ignored."
    )


def format_label_list() -> str:
    """Format the user-selectable labels as a readable list for display."""
    lines = []
    for label, desc in USER_LABELS.items():
        lines.append(f"**{label}** — {desc}")
    lines.append("")
    lines.append("*Priority shortcuts: P0/critical, P1/high, P2/medium, P3/low (case-insensitive)*")
    lines.append("*In a chat report, say it in words or codes: \"label low priority\" = P3, \"label critical\" = P0.*")
    return "\n".join(lines)


# GitHub issue state reasons for closing
CLOSE_REASONS = {
    "completed": "completed",      # Successfully resolved
    "not_planned": "not_planned",  # Won't fix, by design, etc.
    "duplicate": "not_planned",    # Duplicate of another issue
    "wontfix": "not_planned",      # Alias for not_planned
    "invalid": "not_planned",      # Invalid issue
}


# Marker the auto-investigation pipeline looks for to leave an issue alone.
SKIP_AGENT_MARKER = "[skip-agent]"


def issue_title(category: str, title: str) -> str:
    """The title ``create_issue`` posts: the category as a prefix."""
    return f"[{category.capitalize()}] {title}"


def with_skip_agent_marker(body: str) -> str:
    """``body`` as ``create_issue`` posts it with ``skip_agent``."""
    return body + f"\n{SKIP_AGENT_MARKER}\n"


def _usable_link(value) -> str | None:
    """Return ``value`` stripped when it is an http(s) URL with a host, else None."""
    if not isinstance(value, str):
        return None
    link = value.strip()
    try:
        parts = urlsplit(link)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host:
        return None
    return link


class GitHubIssueClient:
    """Async client for creating GitHub issues."""

    def __init__(self, repo: str, token: Optional[str] = None):
        """
        Initialize the GitHub issue client.

        Args:
            repo: Repository in "owner/repo" format
            token: GitHub PAT (defaults to the per-owner env token,
                see resolve_github_token)
        """
        self.repo = repo
        self.token = token or resolve_github_token(repo)
        self.api_base = "https://api.github.com"
        # Outcome of the last create_issue call: "not_sent", "created",
        # "rejected" (GitHub answered 4xx, so no issue exists) or "uncertain"
        # (network error or 5xx: the issue may exist), "timeout" (no answer
        # within GITHUB_REQUEST_TIMEOUT_S: it may exist) or "created_no_link"
        # (GitHub answered 201, so the issue exists, but its body with the
        # link could not be read).
        self.last_create_outcome = "not_sent"

    @property
    def is_configured(self) -> bool:
        """Check if the client has a valid token."""
        return bool(self.token and self.repo)

    async def create_issue(
        self,
        *,
        title: str,
        body: str,
        category: str,
        reporter: str,
        reporter_display_name: str,
        reporter_user_id: int,
        server: str,
        extra_labels: list[str] | None = None,
        skip_agent: bool = False,
        redacted: bool = False,
    ) -> Optional[str]:
        """
        Create a GitHub issue for a Discord report.

        Args:
            title: Issue title
            body: Issue body/details
            category: Report category (error, suggestion, other)
            reporter: Discord username of reporter
            reporter_display_name: Discord display name of reporter
            reporter_user_id: Discord user ID of reporter
            server: Discord server name
            skip_agent: Add the ``[skip-agent]`` marker so the automatic
                investigation pipeline ignores this issue (per-repo toggle)
            redacted: ``body`` is already the complete public issue body; use
                it exactly, with no reporter, category or server header

        Returns:
            GitHub issue URL if successful, None otherwise
        """
        self.last_create_outcome = "not_sent"
        if not self.is_configured:
            logger.warning("GitHub issues not configured (missing GITHUB_TOKEN)")
            return None

        label = CATEGORY_TO_LABEL.get(category, "question")

        # Format the issue body - include display name and user ID for identification
        if redacted:
            issue_body = body
        else:
            issue_body = f"""## Discord Report by {reporter_display_name} ({reporter_user_id})

**Reporter**: {reporter}
**Category**: {category.capitalize()}
**Server**: {server}

### Details

{body}

---
*Auto-created via ChatMaster `/report` command*
"""
        if skip_agent:
            issue_body = with_skip_agent_marker(issue_body)

        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

        labels = [label, "from-discord"]
        if extra_labels:
            for el in extra_labels:
                if el not in labels:
                    labels.append(el)

        payload = {
            "title": issue_title(category, title),
            "body": issue_body,
            "labels": labels,
        }

        url = f"{self.api_base}/repos/{self.repo}/issues"

        self.last_create_outcome = "uncertain"
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=GITHUB_REQUEST_TIMEOUT_S),
            ) as session:
                async with session.post(url, json=payload, headers=headers) as resp:
                    if resp.status == 201:
                        # The issue exists from here, whatever happens to the
                        # body that carries its link.
                        self.last_create_outcome = "created_no_link"
                        data = await resp.json()
                        issue_url = data.get("html_url")
                        issue_number = data.get("number")
                        # Only an http(s) link with a host counts: anything
                        # else (missing, blank, not a string, no host) is
                        # "created, no link".
                        issue_url = _usable_link(issue_url)
                        logger.info(f"Created GitHub issue #{issue_number}: {issue_url}")
                        if issue_url:
                            self.last_create_outcome = "created"
                        else:
                            logger.error(
                                "GitHub created an issue in %s, but its answer held no link",
                                self.repo,
                            )
                        return issue_url
                    else:
                        if 400 <= resp.status < 500:
                            self.last_create_outcome = "rejected"
                        error_text = await resp.text()
                        logger.error(
                            f"Failed to create GitHub issue: {resp.status} - {error_text}"
                        )
                        return None
        except asyncio.TimeoutError:
            if self.last_create_outcome == "rejected":
                # GitHub already answered 4xx; only its error body timed out.
                logger.error("GitHub rejected the issue in %s (its error body timed out)", self.repo)
                return None
            if self.last_create_outcome == "created_no_link":
                # GitHub already answered 201; only the body with the link timed out.
                logger.error(
                    "GitHub created an issue in %s, but its answer with the link timed out",
                    self.repo,
                )
                return None
            self.last_create_outcome = "timeout"
            logger.error(
                "Creating a GitHub issue in %s got no answer within %.0f seconds; "
                "it may or may not exist", self.repo, GITHUB_REQUEST_TIMEOUT_S,
            )
            return None
        except Exception as e:
            if self.last_create_outcome == "created_no_link":
                logger.error(
                    "GitHub created an issue in %s, but its answer with the link "
                    "could not be read: %s", self.repo, e,
                )
            else:
                logger.error(f"Error creating GitHub issue: {e}")
            return None

    async def add_comment(self, issue_number: int, comment: str) -> bool:
        """
        Add a comment to an existing GitHub issue.

        Args:
            issue_number: The issue number
            comment: Comment text

        Returns:
            True if successful, False otherwise
        """
        if not self.is_configured:
            return False

        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

        payload = {"body": comment}
        url = f"{self.api_base}/repos/{self.repo}/issues/{issue_number}/comments"

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(url, json=payload, headers=headers) as resp:
                    if resp.status == 201:
                        logger.info(f"Added comment to GitHub issue #{issue_number}")
                        return True
                    else:
                        error_text = await resp.text()
                        logger.error(
                            f"Failed to add comment to issue #{issue_number}: {resp.status} - {error_text}"
                        )
                        return False
        except Exception as e:
            logger.error(f"Error adding comment to GitHub issue: {e}")
            return False

    async def search_issues(
        self,
        query: str,
        *,
        state: str = "all",
        labels: Optional[list[str]] = None,
        limit: int = 10,
    ) -> list[dict]:
        """
        Search GitHub issues in the repository.

        Args:
            query: Search query text
            state: Issue state filter ("open", "closed", "all")
            labels: Optional list of labels to filter by
            limit: Maximum number of results

        Returns:
            List of issue dicts with keys: number, title, state, html_url, user, created_at, labels
        """
        if not self.is_configured:
            logger.warning("GitHub issues not configured (missing GITHUB_TOKEN)")
            return []

        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

        # Build search query for issues in this repo
        search_q = f"{literal_search_terms(query)} repo:{self.repo} is:issue"
        if state in ("open", "closed"):
            search_q += f" state:{state}"
        if labels:
            for label in labels:
                search_q += f' label:"{label}"'

        params = {
            "q": search_q,
            "per_page": min(limit, 100),
            "sort": "updated",
            "order": "desc",
        }

        url = f"{self.api_base}/search/issues"

        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, params=params, headers=headers) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        items = data.get("items", [])
                        # Only this repository's issues, whatever the query
                        # matched (see literal_search_terms).
                        own_repo = f"/repos/{self.repo}".lower()
                        items = [
                            item for item in items
                            if isinstance(item, dict)
                            and str(item.get("repository_url") or "").lower().endswith(own_repo)
                        ]
                        results = []
                        for item in items[:limit]:
                            results.append({
                                "number": item.get("number"),
                                "title": item.get("title"),
                                "state": item.get("state"),
                                "html_url": item.get("html_url"),
                                "user": item.get("user", {}).get("login", "unknown"),
                                "created_at": item.get("created_at", "")[:10],
                                "labels": [lb.get("name") for lb in item.get("labels", [])],
                            })
                        logger.info(f"GitHub search found {len(results)} issues for query: {query}")
                        return results
                    else:
                        error_text = await resp.text()
                        logger.error(f"GitHub search failed: {resp.status} - {error_text}")
                        return []
        except Exception as e:
            logger.error(f"Error searching GitHub issues: {e}")
            return []

    async def list_issues(
        self,
        *,
        state: str = "open",
        labels: Optional[list[str]] = None,
        limit: int = 25,
    ) -> list[dict]:
        """
        List GitHub issues in the repository.

        Args:
            state: Issue state filter ("open", "closed", "all")
            labels: Optional list of labels to filter by
            limit: Maximum number of results

        Returns:
            List of issue dicts with keys: number, title, state, html_url, user, created_at, updated_at, labels
        """
        if not self.is_configured:
            logger.warning("GitHub issues not configured (missing GITHUB_TOKEN)")
            return []

        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

        params = {
            "state": state,
            "per_page": min(limit, 100),
            "sort": "updated",
            "direction": "desc",
        }
        if labels:
            params["labels"] = ",".join(labels)

        url = f"{self.api_base}/repos/{self.repo}/issues"

        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, params=params, headers=headers) as resp:
                    if resp.status == 200:
                        items = await resp.json()
                        results = []
                        for item in items[:limit]:
                            # Skip pull requests (they show up in issues API)
                            if "pull_request" in item:
                                continue
                            results.append({
                                "number": item.get("number"),
                                "title": item.get("title"),
                                "state": item.get("state"),
                                "state_reason": item.get("state_reason"),
                                "html_url": item.get("html_url"),
                                "user": item.get("user", {}).get("login", "unknown"),
                                "created_at": item.get("created_at", "")[:10],
                                "updated_at": item.get("updated_at", "")[:10],
                                "labels": [lb.get("name") for lb in item.get("labels", [])],
                            })
                        logger.info(f"GitHub list found {len(results)} issues (state={state})")
                        return results
                    else:
                        error_text = await resp.text()
                        logger.error(f"GitHub list failed: {resp.status} - {error_text}")
                        return []
        except Exception as e:
            logger.error(f"Error listing GitHub issues: {e}")
            return []

    async def get_issue(self, issue_number: int) -> Optional[dict]:
        """
        Get a single GitHub issue by number.

        Args:
            issue_number: The issue number

        Returns:
            Issue dict or None if not found
        """
        if not self.is_configured:
            return None

        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

        url = f"{self.api_base}/repos/{self.repo}/issues/{issue_number}"

        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=headers) as resp:
                    if resp.status == 200:
                        item = await resp.json()
                        return {
                            "number": item.get("number"),
                            "title": item.get("title"),
                            "body": item.get("body", ""),
                            "state": item.get("state"),
                            "state_reason": item.get("state_reason"),
                            "html_url": item.get("html_url"),
                            "user": item.get("user", {}).get("login", "unknown"),
                            "created_at": item.get("created_at", "")[:10],
                            "updated_at": item.get("updated_at", "")[:10],
                            "labels": [lb.get("name") for lb in item.get("labels", [])],
                        }
                    elif resp.status == 404:
                        return None
                    else:
                        error_text = await resp.text()
                        logger.error(f"GitHub get issue failed: {resp.status} - {error_text}")
                        return None
        except Exception as e:
            logger.error(f"Error getting GitHub issue: {e}")
            return None

    async def close_issue(
        self,
        issue_number: int,
        *,
        reason: str = "completed",
        comment: Optional[str] = None,
    ) -> bool:
        """
        Close a GitHub issue.

        Args:
            issue_number: The issue number to close
            reason: Close reason - "completed", "not_planned", "duplicate", "wontfix", "invalid"
            comment: Optional comment to add before closing

        Returns:
            True if successful, False otherwise
        """
        if not self.is_configured:
            return False

        # Add comment first if provided
        if comment:
            await self.add_comment(issue_number, comment)

        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

        # Map reason to GitHub state_reason
        state_reason = CLOSE_REASONS.get(reason, "completed")

        payload = {
            "state": "closed",
            "state_reason": state_reason,
        }

        url = f"{self.api_base}/repos/{self.repo}/issues/{issue_number}"

        try:
            async with aiohttp.ClientSession() as session:
                async with session.patch(url, json=payload, headers=headers) as resp:
                    if resp.status == 200:
                        logger.info(f"Closed GitHub issue #{issue_number} as {reason}")
                        return True
                    else:
                        error_text = await resp.text()
                        logger.error(
                            f"Failed to close issue #{issue_number}: {resp.status} - {error_text}"
                        )
                        return False
        except Exception as e:
            logger.error(f"Error closing GitHub issue: {e}")
            return False

    async def reopen_issue(self, issue_number: int, comment: Optional[str] = None) -> bool:
        """
        Reopen a closed GitHub issue.

        Args:
            issue_number: The issue number to reopen
            comment: Optional comment to add when reopening

        Returns:
            True if successful, False otherwise
        """
        if not self.is_configured:
            return False

        # Add comment first if provided
        if comment:
            await self.add_comment(issue_number, comment)

        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

        payload = {
            "state": "open",
            "state_reason": "reopened",
        }

        url = f"{self.api_base}/repos/{self.repo}/issues/{issue_number}"

        try:
            async with aiohttp.ClientSession() as session:
                async with session.patch(url, json=payload, headers=headers) as resp:
                    if resp.status == 200:
                        logger.info(f"Reopened GitHub issue #{issue_number}")
                        return True
                    else:
                        error_text = await resp.text()
                        logger.error(
                            f"Failed to reopen issue #{issue_number}: {resp.status} - {error_text}"
                        )
                        return False
        except Exception as e:
            logger.error(f"Error reopening GitHub issue: {e}")
            return False

    async def repo_visibility(self) -> Literal["public", "private", "internal", "unknown"]:
        """
        Ask GitHub whether the repository is public, private or internal.

        GitHub's ``visibility`` field is read first. An internal repository
        (GitHub Enterprise) reports ``private: true`` but every member of the
        enterprise can read it, so it is "internal", never "private": every
        check that requires "private" fails closed on it. The boolean
        ``private`` field is used only when ``visibility`` is absent.

        Returns "unknown" for anything that is not a clear answer: not
        configured, a non-200 status, an exception, an unrecognised
        ``visibility``, or a 200 body without either field.
        """
        if not self.is_configured:
            return "unknown"

        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

        url = f"{self.api_base}/repos/{self.repo}"

        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=GITHUB_REQUEST_TIMEOUT_S),
            ) as session:
                async with session.get(url, headers=headers) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        if not isinstance(data, dict):
                            logger.warning(f"Repo info for {self.repo} is not an object")
                            return "unknown"
                        # The boolean is a fallback only when GitHub sends no
                        # visibility at all; a null or unknown one is unknown.
                        if "visibility" in data:
                            visibility = data["visibility"]
                            if visibility in ("public", "private", "internal"):
                                return visibility
                            logger.warning(
                                f"Repo info for {self.repo} has an unrecognised visibility"
                            )
                            return "unknown"
                        is_private = data.get("private")
                        if isinstance(is_private, bool):
                            return "private" if is_private else "public"
                        logger.warning(f"Repo info for {self.repo} has no boolean 'private' field")
                        return "unknown"
                    else:
                        logger.warning(f"Failed to get repo info for {self.repo}: {resp.status}")
                        return "unknown"
        except Exception as e:
            logger.error(f"Error checking repo visibility: {e}")
            return "unknown"

    async def is_public_repo(self) -> bool:
        """
        Check if the repository is public.

        Returns:
            True if repo is public, False if private or on any error
        """
        return await self.repo_visibility() == "public"
