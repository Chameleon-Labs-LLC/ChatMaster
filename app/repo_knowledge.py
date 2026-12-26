"""Repository Knowledge Management System.

Handles repository indexing, symbol extraction, and database operations
for the ChatMaster repository support feature.

This module provides:
- Repository cloning and management
- File indexing with metadata
- Symbol extraction (functions, classes, methods)
- Documentation extraction
- Database CRUD operations
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import email.utils
import json
import logging
import math
import os
import re
import signal
import uuid
import tempfile
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional, Tuple

import aiosqlite

from app.errors import UserFacingError
from app.repo_cache import RepoCacheManager
from app.repo_metadata import (
    PUBLIC_PROOF_KEY, PUBLIC_PROOF_VALUE, metadata_dict, parse_metadata_json,
    stamp_visibility_version,
)
from app.repo_security import RepoSecurityFilter, SecurityConfig
from app.time_utils import now_iso, parse_stored_timestamp, utcnow

log = logging.getLogger("llm.repo_knowledge")

# Set on a row whose GitHub identity changed but whose old caches/clones
# could not be removed; storage.set_repo_access writes no grant for it.
IDENTITY_CLEANUP_PENDING_KEY = "identity_cleanup_pending"
# Set (to a failure record: at/status/definite/reason) on a private row whose
# GitHub lookup named a repository id but whose indexed commit could not be
# found in that repository, so no id was recorded and grants stay refused.
# The heal re-runs the same commit check (see refresh_visibility): a success
# records the id and keeps the index, a definite failure purges it (#132
# review).
IDENTITY_UNRESOLVED_KEY = "identity_unresolved"
# Inside an index clone's .git directory: the numeric GitHub repository id the
# checkout was confirmed to belong to. The checkout is shared by every guild
# that indexes owner/repo, so a guild row's stored id says nothing about it.
CHECKOUT_ID_FILE = "chatmaster-github-id"

# What remove_repository did with the index clone.
CLONE_PRESERVED = "preserved"  # not asked to delete it
CLONE_DELETED = "deleted"
CLONE_SHARED = "shared"  # kept: another row uses the same checkout
CLONE_ABSENT = "absent"  # nothing on disk to delete
CLONE_FAILED = "failed"  # deletion failed (or the path was unsafe)
# deletion failed and its retry could not be recorded: manual cleanup needed
CLONE_FAILED_UNQUEUED = "failed_unqueued"
# In the clone root: index checkouts whose deletion failed after /repo remove
# deleted their row, retried later (no owner name starts with a dot).
PENDING_CLONE_DELETIONS_FILE = ".pending-clone-deletions.json"
# Starts the clone error that carries raw git output: not shown in replies.
_CLONE_FAILED_PREFIX = "Git clone failed: "


class RepoUserError(UserFacingError, ValueError):
    """A repository request we refuse, with a message we wrote (#142)."""


class RepoIndexError(UserFacingError, RuntimeError):
    """An index run that stopped, with a message we wrote that tells the
    user what to do next (#142). Its reply shows the message."""


def _flatten_symbols(symbols: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One row per symbol: a class's nested ``methods`` (Python parser) follow
    the class in order. The parser's dicts are not modified. Without this the
    writer stored only the class, never its methods (ChatMaster-ops issue 152)."""
    flat: List[Dict[str, Any]] = []
    for symbol in symbols:
        nested = symbol.get("methods")
        if nested is None:
            flat.append(symbol)
            continue
        flat.append({k: v for k, v in symbol.items() if k != "methods"})
        flat.extend(_flatten_symbols(nested))
    return flat


# Inside the clone root, where _reclone_replacing makes a replacement clone
# before it swaps it in. Starts with a dot, so no owner directory has it.
RECLONE_STAGING_DIR = ".reclone-staging"


def _same_checkout(a: Path, b: Path) -> bool:
    """Whether two clone paths name the same checkout on this filesystem: the
    same directory when both exist (a case-insensitive filesystem folds
    spellings), else the same normalized path."""
    try:
        if a.exists() and b.exists():
            return os.path.samefile(a, b)
    except OSError:
        pass
    return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))

_OWNER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}\Z")
_REPO_RE = re.compile(r"^(?!\.+\Z)[A-Za-z0-9._-]{1,100}\Z")


def validate_repo_components(owner: str, repo: str) -> None:
    """Validate owner/repo against GitHub naming rules.

    Raises:
        ValueError: If either component is not a valid GitHub name
    """
    if not _OWNER_RE.match(owner):
        # The reply does not repeat the input: it is shown to users (#142).
        raise RepoUserError(
            "Invalid repository owner: GitHub owner names use letters, digits and hyphens."
        )
    if not _REPO_RE.match(repo):
        raise RepoUserError(
            "Invalid repository name: use owner/repo or https://github.com/owner/repo."
        )


# Config that git reads from the environment; never inherited, so the
# process environment cannot add credentials or helpers to a git call.
_INHERITED_GIT_CONFIG_RE = re.compile(r"^GIT_CONFIG_(COUNT|KEY_\d+|VALUE_\d+|PARAMETERS)$", re.I)
# Variables that point git at another repository, work tree, index or object
# store. ``git -C <path>`` does not override them, so an inherited value (a
# bot started from a git hook, say) could make a reset or clean act on some
# other checkout. Never inherited (#128 review).
_GIT_LOCATION_VARS = frozenset({
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE",
    "GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM", "GIT_PREFIX",
})


_ANON_HOME: Optional[str] = None


def _anonymous_home() -> str:
    """An empty directory, private to this process, used as HOME for
    anonymous git calls. Git's HTTP transport lets libcurl read a matching
    ~/.netrc entry (CURLOPT_NETRC optional), which no git setting turns
    off; with HOME (and USERPROFILE on Windows) pointing here there is no
    netrc to read (#132 review). Set, not unset: libcurl falls back to the
    passwd entry's home directory when HOME is missing."""
    global _ANON_HOME
    if _ANON_HOME is None or not os.path.isdir(_ANON_HOME):
        _ANON_HOME = tempfile.mkdtemp(prefix="chatmaster-git-anon-")
    return _ANON_HOME


def _git_env(token: Optional[str], *, anonymous: bool = False) -> Dict[str, str]:
    """Environment for a git call: never prompt, and pass a GitHub token as an
    HTTP header through GIT_CONFIG_* variables (git 2.31+), so it appears in
    neither the command line nor .git/config (#28).

    Inherited GIT_CONFIG_* variables and repository-location variables
    (GIT_DIR, GIT_WORK_TREE, ...) are always dropped. With a token, or
    when ``anonymous`` is set, credential helpers and askpass programs are
    disabled (``credential.helper`` set to empty resets the helper list), so
    a refused token can never fall back to the host's stored credentials
    (e.g. a deploy PAT in ~/.git-credentials). ``anonymous`` also ignores
    the system and global git config entirely (#128 review), and points
    HOME/USERPROFILE at an empty directory so libcurl reads no .netrc
    (#132 review).
    """
    env = {
        k: v for k, v in os.environ.items()
        if not _INHERITED_GIT_CONFIG_RE.match(k) and k.upper() not in _GIT_LOCATION_VARS
    }
    env["GIT_TERMINAL_PROMPT"] = "0"
    config: List[Tuple[str, str]] = []
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        config.append(("http.https://github.com/.extraheader", f"AUTHORIZATION: basic {basic}"))
    if token or anonymous:
        config.append(("credential.helper", ""))
        env["GIT_ASKPASS"] = ""
        env["SSH_ASKPASS"] = ""
    if anonymous:
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        home = _anonymous_home()
        env["HOME"] = home
        if os.name == "nt":
            env["USERPROFILE"] = home
        # Drop these as well, in case a curl build reads a netrc or config
        # location from them.
        env.pop("NETRC", None)
        env.pop("CURL_HOME", None)
    if config:
        env["GIT_CONFIG_COUNT"] = str(len(config))
        for i, (key, value) in enumerate(config):
            env[f"GIT_CONFIG_KEY_{i}"] = key
            env[f"GIT_CONFIG_VALUE_{i}"] = value
    return env


async def _run_git(
    args: List[str], *, token: Optional[str] = None, timeout: float = 60,
    anonymous: bool = False, stdout_errors: str = "replace",
) -> Tuple[int, str, str]:
    """Run git without blocking the event loop. Returns (rc, stdout, stderr).

    ``anonymous``: no credentials of any kind (see _git_env), plus
    ``-c credential.helper=`` on the command line.
    ``stdout_errors``: how undecodable stdout bytes are decoded. Paths read
    back from git use "surrogateescape", which keeps their exact bytes
    (os.fsencode restores them); "replace" would name another path.
    Raises asyncio.TimeoutError after ``timeout`` seconds (the process is killed).
    """
    if anonymous:
        args = ["-c", "credential.helper=", *args]
    # Own process group on POSIX, so a timeout also stops the helpers git
    # starts (git-remote-https), which would otherwise keep the pipes open.
    group = {"start_new_session": True} if os.name == "posix" else {}
    proc = await asyncio.create_subprocess_exec(
        "git", *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=_git_env(token, anonymous=anonymous),
        **group,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        # Never leave git running after we stop waiting for it.
        _kill_git(proc, group=bool(group))
        try:
            await asyncio.wait_for(proc.wait(), 10)
        except asyncio.TimeoutError:
            log.warning("git (pid %s) did not exit 10s after kill", proc.pid)
        raise
    return (
        proc.returncode,
        out.decode("utf-8", errors=stdout_errors),
        err.decode("utf-8", errors="replace"),
    )


def _kill_git(proc, *, group: bool) -> None:
    """Kill git, and on POSIX its whole process group (see _run_git)."""
    try:
        if group:
            os.killpg(proc.pid, getattr(signal, "SIGKILL", 9))  # POSIX only
        else:
            proc.kill()
    except ProcessLookupError:
        pass


_URL_CREDENTIALS_RE = re.compile(r"https://[^@\s/]+@github\.com", re.IGNORECASE)


def _redact(text: str, token: Optional[str]) -> str:
    """Remove the token, its basic-auth header form, and any credentials an
    old clone URL carried (https://TOKEN@github.com/...)."""
    if token:
        text = text.replace(token, "***")
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        text = text.replace(basic, "***")
    return _URL_CREDENTIALS_RE.sub("https://***@github.com", text)


# One clone at a time per owner/repo (see _clone_repository).
_CLONE_LOCKS: Dict[str, asyncio.Lock] = {}
# Serializes reads and writes of the pending clone deletions file (see
# RepositoryKnowledge.retry_pending_clone_deletions). Taken after a clone lock,
# never before one.
_PENDING_DELETIONS_LOCK = asyncio.Lock()


def _clear_readonly_tree(path: Path) -> bool:
    """On Windows, clear the read-only attribute on every file and directory
    under path (git marks its pack and object files read-only, and Windows
    refuses to delete those: WinError 5). Links are skipped, so nothing
    outside the tree is touched. Returns True if any attribute was changed.
    The clone root itself is left as it is: git never marks it read-only."""
    import stat
    if os.name != "nt":
        return False

    def is_link(p: str) -> bool:
        # Symlinks and junctions are both reparse points. Checking the
        # attribute works on every Python version (os.path.isjunction is
        # 3.12+). If the entry can't be read, treat it as a link and skip it.
        try:
            attrs = os.lstat(p).st_file_attributes
        except (OSError, AttributeError):
            return True
        return os.path.islink(p) or bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT)

    changed = False
    for root, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = [d for d in dirs if not is_link(os.path.join(root, d))]
        for name in [*files, *dirs]:
            p = os.path.join(root, name)
            try:
                if is_link(p):
                    continue
                mode = os.lstat(p).st_mode
                if not mode & stat.S_IWRITE:
                    os.chmod(p, mode | stat.S_IWRITE)
                    changed = True
            except OSError:
                continue
    return changed


def _rmtree_force(path: Path) -> None:
    """shutil.rmtree, but on Windows a PermissionError from read-only files
    (git's .git/objects) clears the read-only attributes and retries once."""
    import shutil
    try:
        shutil.rmtree(path)
    except PermissionError:
        if not _clear_readonly_tree(path):
            raise
        shutil.rmtree(path)


def _remove_partial_clone(path: Path) -> None:
    """Delete what a failed or interrupted clone left behind. A partial
    directory would otherwise be reused as a valid clone next time."""
    try:
        _rmtree_force(path)
    except FileNotFoundError:
        pass
    except Exception as e:
        log.warning(f"Could not remove partial clone {path}: {e}")


def _git_access_denied(stderr: str) -> bool:
    """True when git's stderr says GitHub refused the request (bad, expired
    or unauthorized credentials, or a repo this identity cannot see)."""
    low = stderr.lower()
    return any(s in low for s in (
        "repository not found", "could not read username", "authentication failed",
        "terminal prompts disabled",
    )) or bool(re.search(r"returned error: 40[13]\b", low))


def _clone_failure_message(owner: str, repo: str, stderr: str, had_token: bool) -> str:
    """A clone error the user can act on, instead of raw git output (#28)."""
    denied = _git_access_denied(stderr)
    if denied and had_token:
        return (
            f"GitHub refused access to {owner}/{repo}. The bot's GitHub token cannot read "
            "it: the token may have expired, or not include this repository."
        )
    if denied:
        return (
            f"GitHub refused access to {owner}/{repo}. It is private or does not exist, "
            "and no GitHub token is set up for it."
        )
    return f"{_CLONE_FAILED_PREFIX}{stderr.strip()[:300]}"


@dataclass
class RepositoryInfo:
    """Repository metadata and statistics."""
    id: int
    guild_id: Optional[str]
    repo_url: str
    repo_owner: str
    repo_name: str
    commit_sha: Optional[str]
    indexed_at: str
    last_updated: Optional[str]
    is_private: bool
    access_level: str
    indexing_mode: str
    file_count: int
    symbol_count: int
    metadata: Dict[str, Any]


@dataclass
class FileInfo:
    """File metadata from repository."""
    id: int
    repo_id: int
    file_path: str
    file_type: str
    language: Optional[str]
    content_hash: str
    line_count: int
    indexed_at: str


@dataclass
class SymbolInfo:
    """Code symbol (function, class, method) information."""
    id: int
    file_id: int
    symbol_type: str  # 'function', 'class', 'method', 'property', 'macro'
    symbol_name: str
    qualified_name: Optional[str]
    line_start: int
    line_end: int
    signature: Optional[str]
    docstring: Optional[str]
    parent_symbol_id: Optional[int]
    # The file's path, read in the same SELECT as the symbol (search_symbols);
    # None where the reader did not join repo_files.
    file_path: Optional[str] = None


# One tolerant parser for every metadata_json reader (see app.repo_metadata)
_parse_metadata_json = parse_metadata_json


SEARCH_CLONE_DIR = "repos-public"
"""Folder (under the repo cache) of RepoSearchManager's clones. Anonymous
clones only (#128); the older "repos" folder may hold clones made with the
host's git credentials and is never read."""


def search_clone_lock(owner: str, repo: str) -> asyncio.Lock:
    """Lock shared by the local-search clone's creation and deletion."""
    return _CLONE_LOCKS.setdefault(f"search:{owner}/{repo}".lower(), asyncio.Lock())


async def _to_thread_drained(fn: Any, *args: Any) -> Any:
    """asyncio.to_thread, but a cancelled caller waits for the worker to
    finish before the cancellation propagates: a worker thread cannot be
    stopped, and the caller's locks must outlive its reads (#128)."""
    task = asyncio.ensure_future(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except BaseException:
                break
        raise


async def _settled_ok(fut: "asyncio.Future[Any]") -> bool:
    """Wait (through further cancellations, as _to_thread_drained does) until
    ``fut`` is done; True when it finished without an error. Used after a
    cancellation, to learn whether a shielded commit went through."""
    while not fut.done():
        try:
            await asyncio.shield(fut)
        except asyncio.CancelledError:
            continue
        except BaseException:
            break
    return not fut.cancelled() and fut.exception() is None


async def _rmtree_strict(path: Path) -> None:
    """Delete a tree in a worker thread. Failures raise, and the tree must be
    gone afterwards. If the caller is cancelled, the worker (which cannot be
    stopped) is waited for first, so a lock the caller holds is not released
    while files are still being deleted; then the cancellation propagates."""
    worker = asyncio.ensure_future(asyncio.to_thread(_rmtree_force, path))
    cancelled = False
    while True:
        try:
            await asyncio.shield(worker)
            break
        except asyncio.CancelledError:
            # Deferred (repeatedly, if need be) until the worker has ended.
            cancelled = True
            if worker.done():
                break
        except Exception:
            # The worker failed (it has ended): handled below, where a
            # cancellation that arrived meanwhile still takes precedence.
            break
    if cancelled:
        if not worker.cancelled():
            worker.exception()  # retrieved; the cancellation takes precedence
        raise asyncio.CancelledError()
    worker.result()
    if path.exists():
        raise OSError(f"{path} still exists after deletion")


# "Not given" for _index_documentation_unlocked's ``prepared`` (None is a
# valid prepared value: the checkout has no README).
_NOT_PREPARED = object()


def _row_identity(row: Any) -> Optional[Tuple[Any, ...]]:
    """What index_repository's decisions depend on, to detect a changed row."""
    if row is None:
        return None
    return (
        row.id, bool(row.is_private), row.access_level, row.commit_sha,
        json.dumps(row.metadata or {}, sort_keys=True, default=str),
    )


class RepoRemovalBlocked(RuntimeError):
    """A removal that keeps the checkout could not clear the checkout's
    queued deletion, so the row was kept (ops #145). The message is fit to
    show the user."""


class PendingLedgerUnreadable(OSError):
    """The pending clone deletions ledger exists but cannot be read."""


def _is_github_id(value: Any) -> bool:
    """True for a GitHub repository id: a positive int (bool excluded).
    Storage applies the same rule to grants (#132 review)."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_restricted(row: Any) -> bool:
    """True when a repo row needs a per-user grant (not plain public)."""
    return bool(row.is_private) or row.access_level != "public"


class PermissionDeniedStatus(int):
    """HTTP 403 that GitHub sent for a repository-specific refusal (access
    blocked, SSO not authorized, ...), not for a rate limit. It equals 403
    everywhere (comparisons, logs, the stored failure record); only the heal
    and the failure records tell it apart: one refused repository does not
    stop the heal pass, and the refusal is a definite failure (#132 review).
    """

    permission_denied = True

    def __new__(cls) -> "PermissionDeniedStatus":
        return super().__new__(cls, 403)


def _is_permission_denied(status: Any) -> bool:
    return isinstance(status, PermissionDeniedStatus)


class RateLimitedStatus(int):
    """HTTP 429, or a 403 sent with a Retry-After header or with no requests
    left and a reset time, carrying GitHub's wait in seconds
    (``retry_after``). It equals the plain status everywhere;
    the heal reports the wait (summary ``retry_after``) so the bot does not
    start another pass before it has passed (#132 review)."""

    retry_after: float

    def __new__(cls, status: int, retry_after: float) -> "RateLimitedStatus":
        obj = super().__new__(cls, status)
        obj.retry_after = retry_after
        return obj


def _retry_after_seconds(value: Any) -> Optional[float]:
    """A Retry-After header value (delta-seconds or an HTTP date) as a
    positive number of seconds; None when absent, unreadable or not in the
    future. Never raises."""
    if value is None:
        return None
    text = str(value).strip()
    try:
        seconds = float(text)
    except (TypeError, ValueError):
        try:
            when = email.utils.parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        seconds = (when - datetime.now(timezone.utc)).total_seconds()
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return seconds


def _reset_wait_seconds(value: Any) -> Optional[float]:
    """An X-RateLimit-Reset header value (UTC epoch seconds) as a positive
    number of seconds from now; None when absent, unreadable or not in the
    future. Never raises."""
    if value is None:
        return None
    try:
        reset = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(reset):
        return None
    seconds = reset - datetime.now(timezone.utc).timestamp()
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return seconds


def _rate_limited(status: int, retry_after: Any, reset: Any = None) -> int:
    """``status`` with GitHub's wait attached, when it gives one: Retry-After,
    or ``reset`` (X-RateLimit-Reset, passed only when no requests remain),
    the time GitHub says to wait until. With both, the later deadline
    (#132 review)."""
    waits = [
        w for w in (_retry_after_seconds(retry_after), _reset_wait_seconds(reset))
        if w is not None
    ]
    return RateLimitedStatus(status, max(waits)) if waits else status


def _failure_is_definite(record: Dict[str, Any]) -> bool:
    """Whether a stored failure record (see _failure_record) is definite: its
    ``definite`` flag, or for an older record without one, a 4xx status
    other than 403/429."""
    definite = record.get("definite")
    if isinstance(definite, bool):
        return definite
    status = record.get("status")
    return isinstance(status, int) and 400 <= status < 500 and status not in (403, 429)


def _heal_stop_status(status: Any) -> bool:
    """True for a status that stops a heal pass (see the default
    ``stop_statuses`` of heal_unverified_visibility): a failed request, a
    rate limit, or a 403 that is not a permission refusal."""
    return status in (0, 403, 429) and not _is_permission_denied(status)


async def _github_status(response: Any) -> int:
    """The status of a non-200 GitHub API response. A 403 becomes a
    PermissionDeniedStatus only when the response shows it is not a rate
    limit: rate-limit headers present with requests remaining, no
    Retry-After, and no "rate limit" in the body. Anything else stays a plain
    403, which the heal treats as a rate limit (stop and back off). A 429, or
    a 403 with Retry-After or with no requests left (X-RateLimit-Reset),
    carries GitHub's wait (RateLimitedStatus)."""
    status = response.status
    if status not in (403, 429):
        return status
    headers = getattr(response, "headers", None) or {}
    try:
        remaining = headers.get("X-RateLimit-Remaining")
        retry_after = headers.get("Retry-After")
        exhausted = remaining is not None and str(remaining).strip() == "0"
        # The primary limit's reset time applies only once it is used up;
        # GitHub says to wait until then (#132 review).
        reset = headers.get("X-RateLimit-Reset") if exhausted else None
    except Exception:
        return status
    if status == 429 or retry_after is not None or reset is not None:
        return _rate_limited(status, retry_after, reset)
    if remaining is None or exhausted:
        return status
    try:
        body = await response.text()
    except Exception:
        return status
    if not isinstance(body, str) or "rate limit" in body.lower():
        return status
    return PermissionDeniedStatus()


class InconclusiveStatus(int):
    """HTTP 422 from a commit lookup whose body does not say the commit is
    missing. GitHub also answers 422 for invalid or throttled requests, so
    it proves nothing either way: the check is retried, the index kept and
    grants stay blocked (#132 review)."""

    def __new__(cls) -> "InconclusiveStatus":
        return super().__new__(cls, 422)


def _is_inconclusive(status: Any) -> bool:
    return isinstance(status, InconclusiveStatus)


class RemovedStatus(int):
    """-1 from refresh_visibility: the row was removed during the lookup.
    ``request_status`` is the lookup's own status (with any Retry-After wait),
    so a rate limit GitHub sent for that request still stops the heal pass,
    although the row is gone (#132 review)."""

    request_status: int

    def __new__(cls, request_status: int) -> "RemovedStatus":
        obj = super().__new__(cls, -1)
        obj.request_status = request_status
        return obj


async def _commit_lookup_status(response: Any) -> int:
    """The status of a non-200 commit lookup (GET .../commits/{sha}): as
    _github_status, except that a 422 is definite (a plain 422) only when
    its message says no commit was found; any other 422 is an
    InconclusiveStatus (#132 review)."""
    if response.status != 422:
        return await _github_status(response)
    try:
        data = await response.json()
    except Exception:
        data = None
    message = data.get("message") if isinstance(data, dict) else None
    if isinstance(message, str) and "no commit found" in message.lower():
        return 422
    return InconclusiveStatus()


def _status_from_record(record: Optional[Dict[str, Any]]) -> int:
    """The status a failure record (see RepositoryKnowledge._failure_record)
    was made from, with GitHub's Retry-After wait (``retry_after``) attached
    again when the record kept one, so the heal still honours it."""
    record = record or {}
    status = record.get("status", 0)
    status = int(status) if isinstance(status, int) and not isinstance(status, bool) else 0
    if status == 403 and record.get("permission_denied") is True:
        # A refusal for this one repository, not a rate limit: the heal
        # records it and goes on to the next row (#132 review).
        return PermissionDeniedStatus()
    wait = record.get("retry_after")
    if (isinstance(wait, (int, float)) and not isinstance(wait, bool)
            and math.isfinite(wait) and wait > 0):
        return RateLimitedStatus(status, float(wait))
    return status


def derive_access_level(is_private: bool, current_level: Optional[str]) -> str:
    """Access level for a repo row after a visibility check.

    A public repository is 'public'. A private one keeps an admin-set
    'private_full' (or an existing 'private_filtered'); anything else
    becomes 'private_filtered'.
    """
    if not is_private:
        return "public"
    if current_level in ("private_filtered", "private_full"):
        return current_level
    return "private_filtered"


def repo_visibility_label(
    is_private: bool, access_level: Optional[str], metadata: Optional[Dict[str, Any]],
    repo_name: Optional[str] = None,
) -> str:
    """Short, user-facing description of a repo row's visibility (#128).

    ``repo_name`` ("owner/name") only fills in the command a moderator is
    asked to run; omitted, a placeholder is shown."""
    meta = metadata_dict(metadata)
    verified = bool(meta.get("visibility_verified"))
    failure = metadata_dict(meta.get("visibility_check_failed"))
    restricted = is_private or access_level != "public"
    # storage.set_repo_access refuses both states: a grant is only possible
    # once an index confirms the repository's GitHub id (#132 review).
    grants_blocked = not _is_github_id(meta.get("id")) or bool(
        meta.get(IDENTITY_CLEANUP_PENDING_KEY)
    )
    until_then = (
        "Until then, `/repo access` grants are refused: its GitHub identity is not "
        "confirmed." if grants_blocked else "Until then, users need `/repo access`."
    )
    if (
        not verified and restricted
        and failure.get("definite") and "commit" in str(failure.get("reason", ""))
    ):
        return (
            "⚠️ Treated as private: the indexed commit is not public on GitHub (it may "
            "have been force-pushed away or deleted). Run `/repo index rebuild:True` to "
            f"re-clone the repository and re-check it. {until_then}"
        )
    if not verified and restricted:
        return (
            "⚠️ Treated as private: GitHub visibility could not be verified. "
            "Check the bot's GitHub token, then re-run `/repo index`. "
            f"{until_then}"
        )
    if restricted:
        if grants_blocked:
            return (
                f"🔒 Private ({access_level}). Its GitHub identity is not confirmed yet, "
                "so `/repo access` grants are refused: ask a moderator to run "
                f"`/repo index {repo_name or 'owner/name'}` first."
            )
        return f"🔒 Private ({access_level}). Users need `/repo access`."
    if metadata_dict(metadata).get("visibility_reindex_needed"):
        return (
            "🌐 Public (verified). Its index was cleared when it became public: "
            "run `/repo index` to rebuild it."
        )
    return "🌐 Public (verified)"


def needs_visibility_heal(
    metadata: Optional[Dict[str, Any]], restricted: bool = False
) -> bool:
    """True when the background visibility heal has work for a row with this
    metadata (see RepositoryKnowledge._heal_settled): unverified, an identity
    cleanup pending, an unconfirmed identity, or (``restricted``) no valid
    GitHub id. ``/repo index`` wakes the heal for such a row, so a transient
    GitHub failure is re-checked without a moderator or a restart (#132
    review)."""
    return not RepositoryKnowledge._heal_settled(metadata_dict(metadata), restricted)


class RepositoryKnowledge:
    """Manages repository indexing, caching, and database operations."""

    def __init__(
        self,
        db: aiosqlite.Connection,
        cache_manager: RepoCacheManager,
        clone_dir: str = ".repo_cache/clones",
        security_filter: Optional[RepoSecurityFilter] = None
    ):
        """Initialize repository knowledge manager.

        Args:
            db: Database connection
            cache_manager: Cache manager for GitHub API responses
            clone_dir: Directory for repository clones
            security_filter: Security filter for private repositories
        """
        self.db = db
        self.cache = cache_manager
        self.clone_dir = Path(clone_dir)
        self.security_filter = security_filter or RepoSecurityFilter()
        self.clone_dir.mkdir(parents=True, exist_ok=True)
        # self.db is one shared connection. Every write group (execute ...
        # commit) holds this lock, so one task's commit cannot commit another
        # task's half-done transaction (e.g. the background visibility heal
        # committing a /repo index mid-way). Never held across network I/O.
        self._write_lock = asyncio.Lock()

    # ========================================================================
    # Repository Indexing
    # ========================================================================

    async def index_repository(
        self,
        repo_url: str,
        guild_id: Optional[str] = None,
        user_id: Optional[str] = None,
        indexing_mode: Optional[str] = None,
        force_refresh: bool = False,
        reclone: bool = False,
    ) -> RepositoryInfo:
        """Index a repository: clone, extract symbols, store in database.

        Args:
            repo_url: GitHub repository URL or owner/repo format
            guild_id: Guild ID (None for global)
            user_id: User ID initiating the index (for auth)
            indexing_mode: 'full', 'docs_only', 'structure_only'; None keeps an
                indexed row's current mode ('full' for a new row). A mode that
                differs from an indexed row's rebuilds its index in that mode.
            force_refresh: Force re-indexing even if already indexed
            reclone: Delete the local clone first and clone the repository's
                current content (``/repo index rebuild:True``). Implies
                force_refresh.

        Returns:
            RepositoryInfo with indexing results

        Raises:
            ValueError: Invalid repository URL
            RuntimeError: Indexing failed
        """
        # Parse repository URL
        owner, repo = self._parse_repo_url(repo_url)
        normalized_url = f"https://github.com/{owner}/{repo}"

        log.info(f"Starting indexing: {normalized_url} (mode: {indexing_mode})")

        # One clone lock per owner/repo (every guild). An index holds it from
        # the clone until its transaction commits or rolls back, so reading
        # the row under it never sees another index's uncommitted row (rows
        # are read on the shared connection). Released before
        # refresh_visibility, whose cleanup takes it.
        lock = _CLONE_LOCKS.setdefault(f"{owner}/{repo}".lower(), asyncio.Lock())
        force_refresh = force_refresh or reclone
        async with lock:
            # Also under the write lock (clone lock first, the established
            # order): a visibility refresh writes without the clone lock, and
            # the shared connection would show its uncommitted row, which a
            # rollback may yet undo (#132 review). Both are released before
            # refresh_visibility, which takes them itself.
            async with self._write_lock:
                existing = await self._resolve_repository(normalized_url, guild_id)
        if existing is not None and existing.repo_url != normalized_url:
            # The same repository spelled in another case (GitHub names are
            # case-insensitive): index the guild's existing row under its
            # stored URL, owner/name and checkout, never a second row next
            # to it (#132 review). The clone lock key is lowercased, so
            # `lock` is already this row's lock.
            log.info(
                "Indexing %s as the existing row %s (id %s)",
                normalized_url, existing.repo_url, existing.id,
            )
            owner, repo = existing.repo_owner, existing.repo_name
            normalized_url = existing.repo_url
        requested_mode = indexing_mode
        if existing and requested_mode is not None and requested_mode != existing.indexing_mode:
            # An explicit mode that differs from the stored one is applied:
            # the index is rebuilt in that mode (from the current checkout,
            # or a fresh clone with rebuild:True). Omitted, the stored mode
            # is kept (#132 review).
            log.info(
                "Re-indexing %s/%s (id %s): mode %s -> %s",
                owner, repo, existing.id, existing.indexing_mode, requested_mode,
            )
            force_refresh = True
        if existing and not force_refresh:
            log.info(f"Repository already indexed (ID: {existing.id})")
            # Issue #128: a row whose visibility was never verified (indexed
            # while the metadata lookup failed, or re-marked private by the
            # visibility migration) is re-checked here, without a re-clone.
            meta = existing.metadata or {}
            # A verified row may still lack a confirmed GitHub id (indexed
            # before ids were recorded, or a reply that carried none), or
            # wait for an identity cleanup: /repo access refuses it until a
            # lookup records the id, so this command performs one (#128
            # review).
            unbound = _is_restricted(existing) and bool(meta.get("visibility_verified")) and (
                not _is_github_id(meta.get("id"))
                or bool(meta.get(IDENTITY_CLEANUP_PENDING_KEY))
            )
            if not meta.get("visibility_verified") or unbound:
                token = await self._user_github_token(user_id)
                existing, refresh_status = await self.refresh_visibility(existing, token)
                if refresh_status == -1:
                    # Removed (/repo remove) after the lookup above: what is
                    # left is the old row, not an indexed repository.
                    raise RepoIndexError(
                        f"{owner}/{repo} was removed while it was being checked. "
                        "Run the index command again to index it."
                    )
                if requested_mode is not None and existing.indexing_mode != requested_mode:
                    # Another /repo index committed a different mode during
                    # the lookup: report a retryable conflict instead of
                    # success in a mode the moderator did not ask for. Run
                    # again, the explicit mode then differs from the stored
                    # one and rebuilds the index in it (#132 review).
                    raise RepoIndexError(
                        f"{owner}/{repo} was re-indexed in {existing.indexing_mode} mode "
                        "while it was being checked. Run the index command again to "
                        f"index it in {requested_mode} mode."
                    )
                meta = existing.metadata or {}
                # The pending-cleanup test reads the refreshed row only: a
                # refresh (this one or a concurrent one) that left a cleanup
                # pending must not be followed by a clone, whatever the row
                # looked like before (#132 review).
                if (
                    not meta.get("visibility_reindex_needed")
                    or meta.get(IDENTITY_CLEANUP_PENDING_KEY)
                    or (
                        not unbound and meta.get("visibility_verified")
                        and not _is_restricted(existing)
                    )
                ):
                    # No clone: nothing was cleared (an unverified row keeps
                    # its index and waits for the next check), an identity
                    # cleanup is still pending, or the row was just verified
                    # public (the next plain /repo index rebuilds it, see
                    # below).
                    return existing
                # The check cleared the old index and the row is still
                # unbound or unverified, or (judged by the refreshed row) it
                # is now verified private: it recorded the id, or it found a
                # public replacement and left the row unverified on the old
                # commit, which no re-check of that commit would ever prove.
                # Rebuild it now (below), which clones and proves the current
                # commit, so the moderator need not run the command twice
                # (#132 review).
            if not meta.get("visibility_reindex_needed"):
                return existing
            # Made public by a visibility check, which cleared its index
            # (see refresh_visibility); rebuild it now.
            log.info(
                "Re-indexing %s/%s (id %s): a visibility check cleared its index",
                owner, repo, existing.id,
            )

        # Fetch GitHub token if user_id provided (only now: a clone needs it)
        token = await self._user_github_token(user_id)

        # The clone lock is held from the clone (or pull) to the end of
        # indexing, so nothing can replace or delete the tree between the
        # proof and the index (#128).
        async with lock:
            # The row as it is before the clone, the lookup and the public
            # proof. A visibility refresh does not take the clone lock and
            # can commit while the proof is in flight (say, making the row
            # private): the final comparison in the write transaction
            # checks against this baseline, not a later read, so such a
            # change fails this run instead of being overwritten (#132
            # review).
            # Under the write lock (clone lock first, as above): the
            # shared connection would otherwise show a refresh's
            # uncommitted row, which a rollback may yet undo (#132
            # review). Released before the clone and the lookups.
            async with self._write_lock:
                locked_row = await self._resolve_repository(normalized_url, guild_id)
                baseline = _row_identity(locked_row)
            if existing is not None and (locked_row is None or locked_row.id != existing.id):
                # The row selected above (whose spelling this run took) was
                # removed while this run waited for the lock. Another row may
                # now match case-insensitively (a legacy row differing only
                # in case): rebuilding it would change a row the moderator
                # did not select, so this is a retryable conflict, before any
                # checkout is touched (#132 review).
                raise RepoIndexError(
                    f"{owner}/{repo} was removed or replaced while it waited to be "
                    "indexed. Run the index command again."
                )
            if locked_row is not None and locked_row.repo_url != normalized_url:
                # Another index created the row in another spelling while
                # this one waited for the lock (both found none at first):
                # adopt its stored URL and owner/name before any checkout is
                # deleted, checked or created, so the checkout path is the
                # one the row (and /repo remove) uses. With no row, the
                # requested spelling stays (#132 review). The lock key is
                # lowercased, so `lock` is already this row's lock.
                log.info(
                    "Indexing %s as the existing row %s (id %s)",
                    normalized_url, locked_row.repo_url, locked_row.id,
                )
                owner, repo = locked_row.repo_owner, locked_row.repo_name
                normalized_url = locked_row.repo_url
            if reclone:
                # A reused clone keeps its old commit; rebuild from upstream.
                old_clone = self._safe_clone_path(owner, repo)
                if old_clone.exists():
                    await _rmtree_strict(old_clone)
            async def checkout_commit(path: Path) -> str:
                sha = (await self._get_commit_sha(path)).strip()
                if not re.fullmatch(r"[0-9a-fA-F]{7,64}", sha):
                    raise RepoIndexError(
                        f"Could not read the cloned commit of {owner}/{repo}; nothing was indexed"
                    )
                # The collectors read the working tree, not git objects, and the
                # checkout may be reused: make it exactly this commit, so nothing
                # modified, untracked or ignored is indexed under its SHA (#128).
                await self._reset_worktree(path, owner, repo)
                return sha

            # True once this run's index transaction has committed.
            published = False
            try:
                # (`baseline` was read above, under this lock.)
                # A checkout already on disk was made for some earlier index;
                # its origin URL alone does not say which GitHub repository
                # it came from (see the identity check below).
                reused_checkout = self._safe_clone_path(owner, repo).exists()
                clone_path = await self._clone_repository_unlocked(owner, repo, token)
                commit_sha = await checkout_commit(clone_path)

                # Always a fresh GitHub lookup, never the metadata cache: the
                # cache may predate a change of visibility, and the GitHub id
                # below decides whether a row's access grants still apply. That
                # includes a row another index created after the first read
                # above found none, so "no row yet" is no reason to trust the
                # cache either (#128 review).
                metadata = await self._fetch_repo_metadata(owner, repo, token, use_cache=False)
                # The repository's identity as GitHub reports it now; None when
                # the lookup failed (the merges below may copy the stored id
                # into metadata, which proves nothing about this checkout).
                fresh_gh_id = metadata.get("id") if metadata.get("visibility_verified") else None
                if reused_checkout and _is_github_id(fresh_gh_id):
                    if self._checkout_github_id(clone_path) != fresh_gh_id:
                        # The reused checkout may hold the repository this
                        # name pointed at before (another GitHub id), made by
                        # this guild or any other: the checkout is shared, so
                        # only its own recorded id counts. Clone again, after
                        # the lookup, so the index is built from the
                        # repository the fresh id names, whether or not the
                        # public proof below succeeds (#128 review).
                        log.info(
                            "Re-cloning %s/%s: its checkout is not known to belong to "
                            "GitHub repository id %s",
                            owner, repo, fresh_gh_id,
                        )
                        # Cloned before the old checkout is replaced, so a
                        # failed clone leaves it in place (ops #145).
                        clone_path = await self._reclone_replacing(owner, repo, token)
                        commit_sha = await checkout_commit(clone_path)
                # Fail closed: only an explicit False is public
                is_private = metadata.get("private") is not False
                # True when the anonymous public proof ended with a stop
                # status (rate limit, failed request): see below.
                proof_stopped = False
                if not is_private:
                    # The clone may be an older one that was reused; only call the
                    # row public when the commit about to be indexed is publicly
                    # reachable in owner/repo (#128).
                    proven, proof_status, reason, definite = await self._prove_public_content(
                        owner, repo, commit_sha, None, metadata.get("id")
                    )
                    if proven:
                        metadata = {**metadata, PUBLIC_PROOF_KEY: PUBLIC_PROOF_VALUE}
                    if not proven:
                        log.warning(
                            "Indexing %s/%s as private: %s", owner, repo, reason
                        )
                        is_private = True
                        proof_stopped = not definite and _heal_stop_status(proof_status)
                        metadata = {
                            **metadata,
                            "private": True,
                            "visibility_verified": False,
                            "visibility_check_failed": self._failure_record(
                                proof_status, reason, definite
                            ),
                        }
                commit_unproven = False
                # The failed commit check's record (transient or definite),
                # kept on the row so the heal retries it (#132 review).
                commit_failure: Optional[Dict[str, Any]] = None
                commit_ok = True
                if is_private and _is_github_id(fresh_gh_id) and proof_stopped:
                    # The anonymous proof was just rate-limited (or its
                    # request failed): the membership check would spend the
                    # same quota while GitHub asks clients to wait. Skip it,
                    # as refresh_visibility does: the row stays restricted
                    # with no grantable id, and the identity is deferred (a
                    # non-definite record the heal retries) (#132 review).
                    commit_ok = False
                    commit_failure = self._failure_record(
                        proof_status, "commit membership check skipped: the public-content "
                        f"proof ended with HTTP {int(proof_status)}", False,
                    )
                elif is_private and _is_github_id(fresh_gh_id):
                    commit_ok, commit_failure = await self._commit_in_repository(
                        owner, repo, fresh_gh_id, commit_sha, token
                    )
                if not commit_ok:
                    commit_unproven = True
                    # The clone and the lookup are separate requests: the
                    # name may have pointed at another repository when the
                    # clone was made. Grants are issued against the recorded
                    # id, so record it only when the indexed commit is in
                    # that repository (a public row is bound by its
                    # anonymous proof instead) (#128 review).
                    log.warning(
                        "Not recording GitHub repository id %s for %s/%s: the indexed "
                        "commit %s could not be found in that repository",
                        fresh_gh_id, owner, repo, commit_sha,
                    )
                    fresh_gh_id = None
                if _is_github_id(fresh_gh_id):
                    self._record_checkout_github_id(clone_path, fresh_gh_id)

                # Re-read the row: it may have changed during the clone and
                # lookups. Committed state only (write lock, as for the
                # baseline); released before the filesystem work below.
                async with self._write_lock:
                    existing = await self._resolve_repository(normalized_url, guild_id)
                if _row_identity(existing) != baseline:
                    raise RepoIndexError(
                        f"{owner}/{repo} changed while it was being indexed; run /repo index again"
                    )
                if requested_mode is None:
                    # Resolved under the lock, from the row this run replaces:
                    # another index may have changed the mode since the first read.
                    indexing_mode = (existing.indexing_mode if existing else None) or "full"
                if existing and not metadata.get("visibility_verified"):
                    # A failed lookup or proof changes only the visibility keys;
                    # the stored GitHub repo id, description and so on are kept.
                    failure = metadata.get("visibility_check_failed")
                    metadata = {
                        **(existing.metadata or {}),
                        "private": True,
                        "visibility_verified": False,
                    }
                    metadata.pop("visibility_reindex_needed", None)
                    metadata.pop(PUBLIC_PROOF_KEY, None)
                    metadata.pop("visibility_check_failed", None)
                    if failure is not None:
                        metadata["visibility_check_failed"] = failure
                    if _is_github_id(fresh_gh_id):
                        # Only the public-content proof failed: the lookup made
                        # just after this clone named the repository, so the
                        # rebuilt index is recorded under that id, not the stored
                        # one (else the next refresh sees a "new" id and purges
                        # this index). The stored id is kept only when the lookup
                        # itself failed (#128 review).
                        metadata["id"] = fresh_gh_id
                if commit_unproven or (not _is_github_id(fresh_gh_id) and (
                    self._checkout_github_id(clone_path) != metadata.get("id")
                )):
                    # (A failed commit check means this index is not proven to
                    # be the looked-up repository's: whatever the checkout
                    # marker says, the row keeps no id to grant against.)
                    # No fresh id (failed lookup, or a reply without one), and
                    # the checkout is not known to be the repository the
                    # stored id names: record no id, so no grant can be issued
                    # against it and the next verified check treats the index
                    # as a new identity's and purges it (#128 review).
                    metadata.pop("id", None)
                if commit_unproven:
                    # The lookup named a repository but the indexed commit was
                    # not found in it (yet): record why, so the heal re-runs
                    # the same check and records the id once it succeeds (or
                    # purges this index on a definite failure). Grants stay
                    # refused meanwhile: the row has no id (#132 review).
                    metadata[IDENTITY_UNRESOLVED_KEY] = commit_failure or self._failure_record(
                        0, "commit membership check failed"
                    )
                elif _is_github_id(fresh_gh_id):
                    # The commit check succeeded (or a public row is bound by
                    # its proof): the id is recorded, nothing to retry. After
                    # a failed lookup an earlier record stays.
                    metadata.pop(IDENTITY_UNRESOLVED_KEY, None)
                promoted = bool(existing) and not is_private and _is_restricted(existing)
                seen = baseline
                if promoted or (not is_private and (existing is None or force_refresh)):
                    # Before the row is public: nothing fetched while it (or this
                    # repo's row in another guild) was restricted may outlive the
                    # change (#128). The shared caches are keyed by owner/repo
                    # alone, so a guild's first public row clears them too, and
                    # so does a forced re-index (the search clone and cached reads
                    # would otherwise keep serving the old commit). This
                    # clone's HEAD is the proven commit, so only the caches and
                    # the search clone go.
                    await self._clear_before_public(owner, repo, commit_sha, drop_index_clone=False)
                elif existing and (existing.metadata or {}).get(IDENTITY_CLEANUP_PENDING_KEY):
                    # A visibility check found a new GitHub id but could not
                    # drop the previous repository's caches and search clone,
                    # and blocked grants until that is done. The new metadata
                    # written below lifts the block, so finish the cleanup
                    # first; a failure here leaves the row (and the block) as
                    # it was (#128 review). This checkout was cloned after the
                    # fresh lookup (or matched its id), so it stays.
                    await self._clear_before_public(owner, repo, commit_sha, drop_index_clone=False)
                if _is_github_id(fresh_gh_id):
                    # The pending cleanup (if any) is done by now, and GitHub
                    # named the repository this checkout belongs to. A failed
                    # proof merges the stored metadata above, mark included,
                    # so drop it here. After a failed lookup the identity is
                    # still unknown and the mark (grant block) stays.
                    metadata.pop(IDENTITY_CLEANUP_PENDING_KEY, None)
                elif existing and (existing.metadata or {}).get(IDENTITY_CLEANUP_PENDING_KEY):
                    # A verified reply without a numeric id replaces the
                    # stored metadata wholesale; carry the block over, since
                    # the identity is still not reconciled (#128 review).
                    metadata[IDENTITY_CLEANUP_PENDING_KEY] = True

                rebuild_files = indexing_mode in ("full", "structure_only")
                rebuild_docs = indexing_mode in ("full", "docs_only")
                # Read the checkout and extract symbols now, in a worker thread
                # and still under the clone lock, so the write transaction below
                # only inserts: the SQLite writer is held for the inserts alone,
                # not for the filesystem walk and parsing.
                prepared_files = (
                    await _to_thread_drained(
                        self._collect_files_and_symbols, clone_path, indexing_mode
                    )
                    if rebuild_files else None
                )
                prepared_readme = (
                    await _to_thread_drained(self._collect_readme, clone_path, owner, repo)
                    if rebuild_docs else None
                )
                if promoted:
                    # A restricted row is about to become public: its index
                    # checkout goes even though its HEAD is the proven commit
                    # (as in refresh_visibility): it may have been cloned with
                    # the restricted row's credentials, and its .git keeps
                    # whatever that fetched. It is read above, so nothing
                    # below needs it. A failed deletion raises, and the row
                    # stays restricted (#132 review).
                    await self._drop_unproven_clone(owner, repo, "", clone_lock_held=True)
                # One transaction: the old index, the row's new visibility and the
                # rebuilt index are published together, or (on any failure) not
                # at all, so a failed re-index leaves the previous index intact.
                async with self._write_tx():
                    # The cleanup above was decided on `existing`; if the row
                    # changed since (removed, re-added, another index), start over.
                    if _row_identity(
                        await self._resolve_repository(normalized_url, guild_id)
                    ) != seen:
                        raise RepoIndexError(
                            f"{owner}/{repo} changed while it was being indexed; run /repo index again"
                        )
                    if existing:
                        repo_id = existing.id
                        # Keep an admin-granted 'private_full' level, otherwise
                        # derive it from visibility
                        access_level = derive_access_level(is_private, existing.access_level)
                        old_gh_id = (existing.metadata or {}).get("id")
                        if not _is_github_id(fresh_gh_id) and (
                            existing.access_level == "private_full"
                            or await self._has_grants_unlocked(repo_id)
                        ):
                            # Grants were issued for one GitHub repository; without
                            # a fresh lookup this checkout may be another one.
                            raise RepoIndexError(
                                f"Could not confirm that {owner}/{repo} is still the GitHub "
                                "repository its access grants were issued for; nothing was "
                                "re-indexed. Run /repo index again later."
                            )
                        # An invalid stored id never equals the fresh one, even
                        # when Python says so (True == 1, 77.0 == 77), as in
                        # refresh_visibility (#132 review).
                        if _is_github_id(fresh_gh_id) and (
                            not _is_github_id(old_gh_id) or old_gh_id != fresh_gh_id
                        ):
                            # A different GitHub repository now has this name, or
                            # the row predates stored ids (#128) so the grants'
                            # repository cannot be told apart from a replacement:
                            # either way they must not carry over (fail closed).
                            log.warning(
                                "%s/%s has a different or first-recorded GitHub repository id (%s -> %s); "
                                "dropping its access grants",
                                owner, repo, old_gh_id, fresh_gh_id,
                            )
                            await self.db.execute(
                                "DELETE FROM repo_access_control WHERE repo_id = ?", (repo_id,)
                            )
                            access_level = derive_access_level(is_private, "private_filtered")
                        # Drop the whole earlier index: what this run does not
                        # rebuild (docs_only skips files, structure_only skips
                        # docs) belongs to an older commit and must not be served
                        # as this one; and earlier indexes may be private content.
                        await self._purge_indexed_content_unlocked(
                            repo_id, files=True, docs=True,
                        )
                        await self._update_repo_index_unlocked(
                            repo_id, commit_sha, indexing_mode, metadata,
                            is_private=is_private, access_level=access_level,
                        )
                    else:
                        repo_id = await self._create_repo_index_unlocked(
                            guild_id, normalized_url, owner, repo, commit_sha,
                            is_private, indexing_mode, metadata
                        )

                    if rebuild_files:
                        file_count, symbol_count = await self._index_files_and_symbols_unlocked(
                            repo_id, clone_path, indexing_mode, prepared=prepared_files
                        )
                    else:
                        file_count, symbol_count = 0, 0
                    if rebuild_docs:
                        await self._index_documentation_unlocked(
                            repo_id, clone_path, owner, repo, prepared=prepared_readme
                        )

                    await self.db.execute(
                        "UPDATE repo_index SET file_count = ?, symbol_count = ?, last_updated = ? WHERE id = ?",
                        (file_count, symbol_count, now_iso(), repo_id)
                    )
                    # aiosqlite runs the commit in its worker thread, so a
                    # cancellation that arrives while it is queued or running
                    # does not stop it. Shield it and, on cancellation, wait
                    # for its outcome (still under the clone lock) before the
                    # handler below decides about the checkout (#132 review).
                    commit = asyncio.ensure_future(self.db.commit())
                    try:
                        await asyncio.shield(commit)
                    except asyncio.CancelledError:
                        published = await _settled_ok(commit)
                        raise
                    published = True
            except BaseException:
                if reclone and not published:
                    # A rebuild that did not publish (refused, failed or
                    # cancelled) must not leave its fresh checkout where a
                    # later index would reuse it by origin URL alone: its
                    # identity was never confirmed (#128 review). A rebuild
                    # whose commit went through keeps its checkout, even when
                    # cancellation arrived during the commit: it is the
                    # checkout of the index that is now current (#132 review).
                    await self._discard_clone(owner, repo)
                raise

        log.info(f"Indexing complete: {file_count} files, {symbol_count} symbols")

        # Return repository info
        return await self.get_repository_by_id(repo_id)

    async def update_repository(self, repo_id: int) -> RepositoryInfo:
        """Update an existing repository index (pull latest changes).

        Args:
            repo_id: Repository ID

        Returns:
            Updated RepositoryInfo

        Raises:
            ValueError: Repository not found
        """
        repo_info = await self.get_repository_by_id(repo_id)
        if not repo_info:
            raise RepoUserError(f"Repository ID {repo_id} not found")

        log.info(f"Updating repository: {repo_info.repo_url}")

        owner, name = repo_info.repo_owner, repo_info.repo_name
        # Token: the server's (resolve_github_token), as for /repo index.
        # Clones no longer keep one in their origin URL (#28).

        # Same lock as cloning: never pull a clone that is still being made.
        lock = _CLONE_LOCKS.setdefault(f"{owner}/{name}".lower(), asyncio.Lock())
        async with lock:
            clone_path = self._safe_clone_path(owner, name)
            if clone_path.exists() and await self._verify_clone_origin(clone_path, owner, name):
                await self._pull_repository(clone_path, owner, name)
            else:
                clone_path = await self._clone_repository_unlocked(owner, name)

        # Re-index with same mode
        return await self.index_repository(
            repo_info.repo_url,
            repo_info.guild_id,
            None,
            repo_info.indexing_mode,
            force_refresh=True
        )

    async def _user_github_token(self, user_id: Optional[str]) -> Optional[str]:
        """The user's stored GitHub token (as Storage.get_github_token returns
        it), read on this instance's own connection. A throwaway
        ``Storage(self.db.path)`` leaked a pooled connection per call and
        needed a ``path`` attribute that aiosqlite connections do not have."""
        if not user_id:
            return None
        async with self.db.execute(
            "SELECT encrypted_token FROM github_tokens WHERE user_id = ?", (str(user_id),)
        ) as cur:
            row = await cur.fetchone()
        return row[0] if row else None

    async def _row_state(self, repo_id: int) -> Optional[Tuple[Any, ...]]:
        """The raw visibility state of one row: (is_private, access_level,
        metadata_json, commit_sha). Compared before and after a lookup, so a
        result that is stale by the time it arrives is discarded."""
        async with self.db.execute(
            "SELECT is_private, access_level, metadata_json, commit_sha "
            "FROM repo_index WHERE id = ?",
            (repo_id,),
        ) as cur:
            row = await cur.fetchone()
        return tuple(row) if row else None

    async def _prove_public_content(
        self,
        owner: str,
        repo: str,
        commit_sha: Optional[str],
        stored_repo_id: Any,
        lookup_repo_id: Any,
    ) -> Tuple[bool, int, str, bool]:
        """Prove that already-indexed content is public, not just the name.

        A repo can be renamed or transferred and a public repo can take its
        old name; the name then resolves to a public repo while the row still
        holds the old private commit and symbols. So before a row becomes
        public: when the row knows GitHub's numeric repo id, the lookup must
        return the same id, and an anonymous GET of the indexed commit in
        the repository with that numeric id must return HTTP 200 with that
        commit. The commit request names the id, not owner/repo: a rename or
        transfer between the lookup and the commit request would otherwise
        let another repository under the same name answer for it. A row
        with no recorded id is bound to the id the lookup just returned (the
        id it is stored under on promotion); with no valid id at all
        nothing is proven (#132 review).

        Returns:
            (proven, status, reason, definite). ``definite`` is False for
            failures that may clear by themselves (request error, 403, 429,
            5xx), so the startup heal does not back off on those.
        """
        if _is_github_id(stored_repo_id):
            if lookup_repo_id != stored_repo_id or not _is_github_id(lookup_repo_id):
                return False, 200, "GitHub repository id changed (renamed or replaced)", True
        if not _is_github_id(lookup_repo_id):
            # Nothing to bind the commit to: a name-only check could be
            # answered by another repository. Not definite: the lookup
            # reply was unreadable, so the heal retries it.
            return False, 200, "GitHub lookup returned no repository id to bind the proof", False
        sha = (commit_sha or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{7,64}", sha):
            return False, 200, "no indexed commit to check", True
        data, status = await self._get_commit_json(owner, repo, sha, lookup_repo_id)
        returned = data.get("sha") if isinstance(data, dict) else None
        returned_ok = isinstance(returned, str) and re.fullmatch(r"[0-9a-fA-F]{40,64}", returned)
        if status == 200 and returned_ok and returned.lower().startswith(sha):
            return True, 200, "", True
        # A 403 is transient (a rate limit) unless GitHub showed it is a
        # refusal for this repository (see _github_status).
        # A 422 that does not say the commit is missing is inconclusive
        # (see _commit_lookup_status), so it is retried too (#132 review).
        transient = status == 0 or (
            status in (403, 429) and not _is_permission_denied(status)
        ) or status >= 500 or _is_inconclusive(status)
        if status == 200 and not returned_ok:
            # A body that is not a dict, or one without a valid ``sha``
            # string, cannot establish a mismatch. Not definite: the heal
            # schedules another pass (retry_later) instead of waiting out the
            # definite-failure backoff (#132 review).
            return False, 200, "anonymous commit lookup returned an unreadable response", False
        if status == 200:
            return False, 200, "anonymous commit lookup returned another commit", True
        return False, status, f"indexed commit is not publicly reachable (HTTP {status})", not transient

    async def _get_commit_json(
        self, owner: str, repo: str, sha: str, gh_id: int
    ) -> Tuple[Optional[Dict[str, Any]], int]:
        """Anonymous GET /repositories/{gh_id}/commits/{sha} (never a token):
        the commit is looked up in the repository with that numeric id, not
        whatever owner/repo names at the time (#132 review). ``owner`` and
        ``repo`` are for logging only.
        Returns (json on HTTP 200 else None, status; 0 when the request failed)."""
        import aiohttp

        if not _is_github_id(gh_id):
            return None, 0
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"https://api.github.com/repositories/{int(gh_id)}/commits/{sha}",
                    headers={"Accept": "application/vnd.github.v3+json"},
                    timeout=aiohttp.ClientTimeout(total=30),
                ) as response:
                    if response.status != 200:
                        return None, await _commit_lookup_status(response)
                    try:
                        return await response.json(), 200
                    except (aiohttp.ContentTypeError, ValueError, RecursionError) as e:
                        # As in _get_repo_json: the server answered, so a bad
                        # body keeps its status and the heal goes on to the
                        # next row; the proof fails (row stays restricted).
                        log.warning(f"Unreadable GitHub commit for {owner}/{repo}: {e}")
                        return None, response.status
        except Exception as e:
            log.warning(f"GitHub commit check for {owner}/{repo} failed: {e}")
            return None, 0

    async def _commit_in_repository(
        self, owner: str, repo: str, gh_id: int, sha: str, token: Optional[str]
    ) -> Tuple[bool, Optional[Dict[str, Any]]]:
        """Whether GitHub serves ``sha`` from the repository with numeric id
        ``gh_id`` (GET /repositories/{id}/commits/{sha}, with the token used
        for this repository).

        Returns (True, None) on success. Any other answer, or a failed
        request, is (False, failure record) (see _failure_record): a
        transient failure (request error, rate limit, 5xx, unreadable
        reply, a 422 that does not say the commit is missing) has
        ``definite`` False, so the heal retries it; a definite one (a 422
        naming a missing commit, a reply for another commit) is True
        (#132 review). A permission refusal (a 403 that is not a rate
        limit), a 401 (rejected token) or a 404 (repository not visible to
        the credentials) is not definite either: credentials that may read the
        repository's metadata but not its commits say nothing about the
        commit, so the index is kept and grants stay blocked until a check
        succeeds (#132 review). A rate limit's Retry-After wait is kept in
        the record (``retry_after``)."""
        import aiohttp

        reason = f"commit {sha} membership check in GitHub repository {gh_id}"
        sha = (sha or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{7,64}", sha) or not _is_github_id(gh_id):
            return False, self._failure_record(0, reason + ": invalid commit or id", True)
        headers = {"Accept": "application/vnd.github.v3+json"}
        from app.github_issues import resolve_github_token
        auth_token = token or resolve_github_token(f"{owner}/{repo}")
        if auth_token:
            headers["Authorization"] = f"token {auth_token}"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"https://api.github.com/repositories/{gh_id}/commits/{sha}",
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=30),
                ) as response:
                    if response.status != 200:
                        status = await _commit_lookup_status(response)
                        log.warning(
                            "Commit check of %s in GitHub repository %s returned HTTP %s",
                            sha, gh_id, response.status,
                        )
                        # 401 (a rejected or revoked token) and 404 (a token,
                        # or none, that cannot see the repository) say
                        # nothing about the commit either: GitHub reports a
                        # missing commit as a 422. Inconclusive, like a
                        # permission 403: the index is kept and grants stay
                        # blocked until a check succeeds (#132 review).
                        inconclusive = _is_permission_denied(status) or int(status) in (401, 404)
                        record = self._failure_record(
                            status, f"{reason} returned HTTP {int(status)}",
                            False if inconclusive else None,
                        )
                        wait = getattr(status, "retry_after", None)
                        if wait is not None:
                            # GitHub's Retry-After, so refresh_visibility can
                            # hand it to the heal (_status_from_record).
                            record["retry_after"] = wait
                        return False, record
                    try:
                        data = await response.json()
                    except (aiohttp.ContentTypeError, ValueError, RecursionError) as e:
                        log.warning(
                            "Unreadable commit check reply for %s in GitHub repository %s: %s",
                            sha, gh_id, e,
                        )
                        return False, self._failure_record(
                            200, f"{reason}: unreadable reply", False
                        )
        except Exception as e:
            log.warning(f"Commit check of {sha} in GitHub repository {gh_id} failed: {e}")
            return False, self._failure_record(0, f"{reason} failed: {type(e).__name__}")
        returned = data.get("sha") if isinstance(data, dict) else None
        if not isinstance(returned, str) or not re.fullmatch(r"[0-9a-fA-F]{40,64}", returned):
            # HTTP 200 without a readable commit SHA ({} or {"sha": null}):
            # like an undecodable body, it proves nothing either way, so the
            # check is retried and the index kept; only a valid SHA for
            # another commit is a definite mismatch (#132 review).
            log.warning(
                "Commit check of %s in GitHub repository %s returned no readable SHA", sha, gh_id
            )
            return False, self._failure_record(200, f"{reason}: unreadable reply", False)
        if returned.lower().startswith(sha):
            return True, None
        log.warning(
            "Commit check of %s in GitHub repository %s answered for another commit", sha, gh_id
        )
        return False, self._failure_record(200, f"{reason}: answered for another commit", True)

    @staticmethod
    def _failure_record(status: int, reason: str = "", definite: Optional[bool] = None) -> Dict[str, Any]:
        if definite is None:
            definite = (
                400 <= status < 500 and status not in (403, 429)
                and not _is_inconclusive(status)
            ) or _is_permission_denied(status)
        record: Dict[str, Any] = {"at": now_iso(), "status": int(status), "definite": definite}
        if _is_permission_denied(status):
            record["permission_denied"] = True
        if reason:
            record["reason"] = reason
        return record

    async def _block_after_failed_identity_cleanup(
        self, repo_id: int, snapshot: Tuple[Any, ...], owner: str, name: str, new_gh_id: Any
    ) -> None:
        """After a failed cleanup for a changed GitHub identity: revoke the
        row's grants, make it private (private_filtered), clear its index and
        mark it IDENTITY_CLEANUP_PENDING_KEY, which set_repo_access refuses.
        The stored id is kept, so the next check sees the change again and
        retries the cleanup. A row that changed meanwhile is left alone.
        Errors are logged; the caller re-raises the cleanup's own error."""
        try:
            async with self._write_tx():
                if await self._row_state(repo_id) != snapshot:
                    return
                await self.db.execute(
                    "DELETE FROM repo_access_control WHERE repo_id = ?", (repo_id,)
                )
                await self._purge_indexed_content_unlocked(repo_id, files=True, docs=True)
                meta = _parse_metadata_json(snapshot[2])
                meta.update({
                    "private": True,
                    "visibility_verified": False,
                    "visibility_reindex_needed": True,
                    IDENTITY_CLEANUP_PENDING_KEY: True,
                })
                meta.pop(PUBLIC_PROOF_KEY, None)
                await self.db.execute(
                    "UPDATE repo_index SET is_private = 1, access_level = 'private_filtered', "
                    "file_count = 0, symbol_count = 0, metadata_json = ? WHERE id = ?",
                    (json.dumps(stamp_visibility_version(meta)), repo_id),
                )
                await self.db.commit()
            log.warning(
                "%s/%s (id %s): cleanup for a new GitHub repository id (%s) failed; "
                "grants revoked and new grants blocked until it succeeds",
                owner, name, repo_id, new_gh_id,
            )
        except Exception as e:
            log.error(
                "%s/%s (id %s): could not revoke grants after a failed identity cleanup: %s",
                owner, name, repo_id, e,
            )

    async def _has_grants_unlocked(self, repo_id: int) -> bool:
        """True when any user holds an access grant for the row (the caller
        holds the write transaction)."""
        async with self.db.execute(
            "SELECT 1 FROM repo_access_control WHERE repo_id = ? LIMIT 1", (repo_id,)
        ) as cur:
            return await cur.fetchone() is not None

    async def refresh_visibility(
        self, repo_info: RepositoryInfo, token: Optional[str] = None
    ) -> Tuple[RepositoryInfo, int]:
        """Re-check one row's GitHub visibility and store the result (#128).

        Only the visibility columns and metadata change; the clone, the
        file/symbol index and ``last_updated`` (shown as the index time) are
        untouched. A failed check fails closed: the row becomes (or stays)
        private and unverified, and the failure is recorded in metadata
        (``visibility_check_failed``) so the startup heal can back off.

        A row only becomes public when its indexed content is proven public
        (see _prove_public_content); a public name alone is not enough.

        Optimistic concurrency: the row's raw state is read before the
        lookup and again under the write lock; if anything changed meanwhile
        (another refresh, /repo index, an admin), this result is stale and is
        discarded, whatever it says.

        Returns:
            (updated RepositoryInfo, final HTTP status of the lookup; 0 when
            the request raised; -1 when the row no longer exists)
        """
        # Committed state only: an open write group (e.g. /repo remove's
        # uncommitted DELETE) shows on the shared connection and may yet be
        # rolled back. The lock is released before the GitHub lookup
        # (#132 review).
        async with self._write_lock:
            snapshot = await self._row_state(repo_info.id)
        if snapshot is None:
            return repo_info, -1
        snap_meta = _parse_metadata_json(snapshot[2])
        owner, name = repo_info.repo_owner, repo_info.repo_name

        # Always ask GitHub: a re-check must see a repo made private since
        # its (public) metadata was cached.
        metadata, status = await self._fetch_repo_metadata_with_status(
            owner, name, token, use_cache=False
        )
        verified = bool(metadata.get("visibility_verified"))
        # Whether GitHub answered for this name at all. Kept apart from
        # ``verified``, which a failed public-content proof clears: a proof
        # that fails because the name now points at a public replacement
        # must still count as an identity change (#128 review).
        lookup_ok = verified
        is_private = True if not verified else metadata.get("private") is not False
        failure: Optional[Dict[str, Any]] = None
        # The anonymous public-content proof ended on a status that stops the
        # heal (rate limit, failed request): no further request this time.
        proof_stopped = False
        if not verified:
            failure = self._failure_record(status)
        elif not is_private:
            proven, proof_status, reason, definite = await self._prove_public_content(
                owner, name, snapshot[3], snap_meta.get("id"), metadata.get("id")
            )
            if proven:
                metadata = {**metadata, PUBLIC_PROOF_KEY: PUBLIC_PROOF_VALUE}
            if not proven:
                log.warning(
                    "Not marking %s/%s (id %s) public: %s; it stays private until "
                    "it is re-indexed from public content",
                    owner, name, repo_info.id, reason,
                )
                verified = False
                is_private = True
                status = proof_status
                failure = self._failure_record(proof_status, reason, definite)
                proof_stopped = not definite and _heal_stop_status(proof_status)

        snap_restricted = bool(snapshot[0]) or snapshot[1] != "public"

        # A private row indexed while its commit could not be found in the
        # looked-up repository (IDENTITY_UNRESOLVED_KEY) has no id. Re-run
        # the index's own proof, the commit check against the id GitHub
        # names now: a success records that id; a transient failure changes
        # nothing and is retried later; a definite one falls through to the
        # identity-change path below. Recording an id where none (or an
        # invalid one) was stored is an identity change either way: the
        # row's grants go; its index is purged unless the commit check
        # proved the indexed commit (#132 review).
        commit_proven = False
        identity_deferred = False
        commit_failure: Optional[Dict[str, Any]] = None
        identity_unresolved = bool(
            lookup_ok and is_private and _is_github_id(metadata.get("id"))
            and isinstance(snap_meta.get(IDENTITY_UNRESOLVED_KEY), dict)
            and not _is_github_id(snap_meta.get("id"))
            and not snap_meta.get(IDENTITY_CLEANUP_PENDING_KEY)
            and snapshot[3]
        )
        if identity_unresolved and proof_stopped:
            # The anonymous proof was just rate-limited (or its request
            # failed): the membership check would spend the same quota while
            # GitHub asks clients to wait. Skip it; the identity stays
            # deferred (no id, no cleanup) and the stop status is returned,
            # so the heal pass stops and retries later (#132 review).
            identity_deferred = True
            commit_failure = self._failure_record(
                status, "commit membership check skipped: the public-content proof "
                f"ended with HTTP {int(status)}", False,
            )
            log.warning(
                "%s/%s (id %s): the public-content proof ended with HTTP %s; the commit "
                "membership check is skipped and its identity stays unconfirmed",
                owner, name, repo_info.id, int(status),
            )
        elif identity_unresolved:
            commit_proven, commit_failure = await self._commit_in_repository(
                owner, name, metadata["id"], snapshot[3], token
            )
            if not commit_proven and not (commit_failure or {}).get("definite"):
                identity_deferred = True
                if commit_failure is not None and not _heal_stop_status(status):
                    # The row's failure record keeps this check's status; the
                    # returned status only replaces one that would not stop
                    # the heal pass, so a rate limit (or failed request) the
                    # anonymous proof just hit still stops it (#132 review).
                    # Typed: a Retry-After wait reaches the heal (#132 review).
                    status = _status_from_record(commit_failure)
                log.warning(
                    "%s/%s (id %s): the indexed commit's membership in GitHub repository %s "
                    "could not be checked (%s); its identity stays unconfirmed and is "
                    "retried later", owner, name, repo_info.id, metadata.get("id"),
                    (commit_failure or {}).get("reason", "unknown failure"),
                )

        async def still_current() -> bool:
            # Committed state only: wait for any open write group (a refresh
            # of the same row may hold an uncommitted change that a rollback
            # undoes). Called with the clone lock held, never the write
            # lock, so the lock order holds (#132 review).
            async with self._write_lock:
                return await self._row_state(repo_info.id) == snapshot

        # A new (or first-recorded) id, or an earlier identity change whose
        # cleanup failed: either way the old caches and clones go now. Not
        # while the commit check above is deferred: nothing is recorded.
        new_identity = (
            lookup_ok and _is_github_id(metadata.get("id")) and not identity_deferred
            and (
                # An invalid stored id is never "the same": True == 1 and
                # 77.0 == 77 in Python (#132 review).
                not _is_github_id(snap_meta.get("id"))
                or snap_meta.get("id") != metadata.get("id")
                or bool(snap_meta.get(IDENTITY_CLEANUP_PENDING_KEY))
            )
        )
        # Cleanup and publication are one step under the index's clone lock
        # (#132 review): a concurrent /repo index could otherwise take the
        # lock between the cleanup and the commit below, leave a credentialed
        # checkout and then fail without changing the row (rollback), so the
        # final state check would pass and the row would turn public with an
        # unproven checkout on disk. Lock order is the one index_repository
        # and remove_repository use: the clone lock first, then the write
        # lock (_write_tx); nothing takes the clone lock while holding the
        # write lock, and the search-clone lock is only ever taken inside the
        # clone lock, so this cannot deadlock. Only a refresh that drops the
        # index clone takes the lock; the others change only the row and need
        # not wait for a running index.
        drop_clone = (verified and not is_private and snap_restricted) or new_identity
        clone_lock: Any = (
            _CLONE_LOCKS.setdefault(f"{owner}/{name}".lower(), asyncio.Lock())
            if drop_clone else nullcontext()
        )
        async with clone_lock:
            try:
                if verified and not is_private and snap_restricted:
                    # About to make a restricted row public: first remove
                    # everything fetched while it was restricted (caches, the
                    # search clone and the index checkout). If this fails or
                    # is cancelled, the row is still restricted (#128).
                    # The index checkout goes even when its HEAD is the
                    # proven commit: the proof covers the commit, not how
                    # the checkout was made (it may have been cloned with a
                    # token, and its .git holds whatever that fetched), and
                    # nothing records an anonymous provenance for it. The
                    # index rows stay (the commit is proven public); a later
                    # /repo index or update re-clones (#132 review).
                    await self._clear_before_public(
                        owner, name, "", drop_index_clone=True,
                        still_current=still_current, clone_lock_held=True,
                    )
                elif new_identity:
                    # The name now points at a different (or not yet recorded)
                    # GitHub repository: what was fetched for the old one must not
                    # be served to anyone granted the new one. Drop the caches and
                    # every clone; the index goes in the transaction below.
                    # (A checkout still at a commit just proven to be in the
                    # new repository is kept for the rebuild.)
                    await self._clear_before_public(
                        owner, name, (snapshot[3] or "") if commit_proven else "",
                        drop_index_clone=True, still_current=still_current,
                        clone_lock_held=True,
                    )
            except BaseException:
                if new_identity:
                    # The caches or clones could not be dropped. The previous
                    # repository's grants must not survive that: revoke them,
                    # make the row private, clear its index and block new grants
                    # until a later check completes the cleanup (#128 review).
                    await self._block_after_failed_identity_cleanup(
                        repo_info.id, snapshot, owner, name, metadata.get("id")
                    )
                raise

            async with self._write_tx():
                if await self._row_state(repo_info.id) != snapshot:
                    log.info(
                        "Visibility result for %s/%s (id %s) is stale (the row changed "
                        "during the lookup); discarding it",
                        owner, name, repo_info.id,
                    )
                    current = await self.get_repository_by_id(repo_info.id)
                    if current is None:
                        # Removed during the lookup: report it as removed, so no
                        # caller mistakes the old row for a current one. The
                        # request's own status goes with it (RemovedStatus).
                        return repo_info, RemovedStatus(status)
                    return current, status
                current = await self.get_repository_by_id(repo_info.id)
                if current is None:
                    return repo_info, RemovedStatus(status)
                current_meta = dict(current.metadata or {})
                restricted = current.is_private or current.access_level != "public"
                old_gh_id, new_gh_id = current_meta.get("id"), metadata.get("id")
                # Any newly recorded id is an identity change, including a
                # first-recorded one whose indexed commit was just proven to
                # be in that repository: a grant written before ids were
                # required (or against an invalid stored id) was never tied
                # to this repository, so it must not start authorizing it
                # now. A deferred check records nothing (#132 review).
                # An invalid stored id never equals the new one, even when
                # Python says so (True == 1, 77.0 == 77; #132 review).
                identity_changed = (
                    lookup_ok and _is_github_id(new_gh_id)
                    and (not _is_github_id(old_gh_id) or old_gh_id != new_gh_id)
                    and not identity_deferred
                )
                if identity_changed:
                    # The name now points at another GitHub repository, or the row
                    # predates stored ids so its grants cannot be tied to this one:
                    # grants must not authorize reads of a possible replacement,
                    # and the stored id is about to change, so drop them now.
                    log.warning(
                        "%s/%s (id %s) has a different or first-recorded GitHub repository id (%s -> %s); "
                        "dropping its access grants",
                        owner, name, current.id, old_gh_id, new_gh_id,
                    )
                    await self.db.execute(
                        "DELETE FROM repo_access_control WHERE repo_id = ?", (current.id,)
                    )

                promoted = verified and not is_private and restricted
                # A row whose identity changed keeps no index from the previous
                # repository, public or not: a grant made before the next rebuild
                # would otherwise read its symbols and docs under the new id, and
                # a plain /repo index would keep serving them (#128 review).
                # Except a restricted row whose indexed commit was just proven
                # to be in the repository now recorded: every /repo index
                # replaces the whole earlier index, so its content is that
                # commit's, of this repository. Its grants still go (above)
                # and its caches were dropped; the index stays (#132 review).
                kept_proven_index = commit_proven and is_private and not promoted
                purge_index = promoted or (identity_changed and not kept_proven_index)
                if verified:
                    merged = {**current_meta, **metadata}
                    merged.pop("visibility_check_failed", None)
                    if is_private:
                        merged.pop(PUBLIC_PROOF_KEY, None)
                else:
                    # Failed lookup or proof: change only the visibility keys, so
                    # the stored description/language/stars/id are kept.
                    merged = {
                        **current_meta,
                        "private": True,
                        "visibility_verified": False,
                        "visibility_check_failed": failure,
                    }
                    merged.pop(PUBLIC_PROOF_KEY, None)
                    if identity_changed:
                        # The proof failed, but GitHub named another repository:
                        # record its id, so the grants dropped above are not
                        # judged against the old one again.
                        merged["id"] = new_gh_id
                if identity_deferred:
                    # The commit check could not run to an answer: keep the
                    # row without an id (grants stay refused) and record the
                    # failure, so the heal retries it (#132 review).
                    merged.pop("id", None)
                    merged[IDENTITY_UNRESOLVED_KEY] = commit_failure or self._failure_record(
                        0, "commit membership check failed"
                    )
                elif commit_proven:
                    merged["id"] = new_gh_id
                    merged.pop(IDENTITY_UNRESOLVED_KEY, None)
                elif identity_changed:
                    # The index (proven or not) is purged below under the new
                    # id: nothing is left to prove.
                    merged.pop(IDENTITY_UNRESOLVED_KEY, None)
                if lookup_ok and _is_github_id(new_gh_id) and not identity_deferred:
                    # GitHub named the repository and any identity cleanup above
                    # succeeded. A reply without a numeric id reconciles nothing,
                    # so the block stays (#128 review).
                    merged.pop(IDENTITY_CLEANUP_PENDING_KEY, None)
                if purge_index:
                    # Promotion: proven is the indexed commit, not the files,
                    # symbols and docs left by earlier (possibly private)
                    # indexes. Identity change: they belong to the previous
                    # repository. Either way they go in this commit, and the
                    # next /repo index rebuilds them (#128).
                    await self._purge_indexed_content_unlocked(
                        current.id, files=True, docs=True
                    )
                    merged["visibility_reindex_needed"] = True
                access_level = derive_access_level(
                    is_private, "private_filtered" if identity_changed else current.access_level
                )

                if (is_private, access_level) != (current.is_private, current.access_level):
                    log.info(
                        "Repository visibility for %s/%s (id %s) changed: %s/%s -> %s/%s (verified=%s)",
                        current.repo_owner, current.repo_name, current.id,
                        "private" if current.is_private else "public", current.access_level,
                        "private" if is_private else "public", access_level, verified,
                    )
                if purge_index:
                    await self.db.execute(
                        "UPDATE repo_index SET file_count = 0, symbol_count = 0 WHERE id = ?",
                        (current.id,),
                    )
                await self.db.execute(
                    "UPDATE repo_index SET is_private = ?, access_level = ?, metadata_json = ? "
                    "WHERE id = ?",
                    (int(is_private), access_level, json.dumps(stamp_visibility_version(merged)),
                     current.id),
                )
                await self.db.commit()
                updated = await self.get_repository_by_id(current.id)
            return (updated or current), status

    @staticmethod
    def _recent_definite_failure(
        metadata: Dict[str, Any], retry_after_seconds: float,
        key: str = "visibility_check_failed",
    ) -> bool:
        """True when the row's last visibility check failed for a reason that
        will not clear by itself soon (e.g. 404: deleted, renamed, or private
        to a token we lack; or indexed content that is not public) less than
        ``retry_after_seconds`` ago. Transient failures (request error, 403,
        429, 5xx) never count. ``key`` names the failure record to read
        (IDENTITY_UNRESOLVED_KEY for a failed commit membership check)."""
        failed = metadata.get(key)
        if not isinstance(failed, dict) or retry_after_seconds <= 0:
            return False
        if not _failure_is_definite(failed):
            return False
        at = parse_stored_timestamp(failed.get("at")) if isinstance(failed.get("at"), str) else None
        if at is None:
            return False
        return (utcnow() - at).total_seconds() < retry_after_seconds

    @classmethod
    def _heal_settled(cls, meta: Dict[str, Any], restricted: bool = False) -> bool:
        """True when the heal has nothing to do for a row: verified, no
        identity cleanup pending, and no unconfirmed identity (a commit
        membership check that failed at index time, #132 review). A
        ``restricted`` row also needs a valid GitHub id: without one its
        reads and grants are refused, so a legacy verified row that never
        recorded one is re-checked too (#132 review)."""
        return bool(meta.get("visibility_verified")) and not meta.get(
            IDENTITY_CLEANUP_PENDING_KEY
        ) and not meta.get(IDENTITY_UNRESOLVED_KEY) and (
            not restricted or _is_github_id(meta.get("id"))
        )

    @classmethod
    def _heal_backoff(cls, meta: Dict[str, Any], retry_after_seconds: float) -> bool:
        """True when the row's last failure (a visibility check, or for a
        verified row its commit membership check) was definite and recent.
        An unverified row whose commit membership check failed transiently
        is never backed off: that check is retried on the next pass, whatever
        the visibility failure (#132 review)."""
        unresolved = meta.get(IDENTITY_UNRESOLVED_KEY)
        if (
            not meta.get("visibility_verified") and isinstance(unresolved, dict)
            and not _failure_is_definite(unresolved)
        ):
            return False
        if meta.get("visibility_verified"):
            return cls._recent_definite_failure(
                meta, retry_after_seconds, IDENTITY_UNRESOLVED_KEY
            )
        return cls._recent_definite_failure(meta, retry_after_seconds)

    async def heal_unverified_visibility(
        self,
        delay_seconds: float = 2.0,
        stop_statuses: Tuple[int, ...] = (0, 403, 429),
        retry_after_seconds: float = 24 * 3600,
    ) -> Dict[str, Any]:
        """Re-check every repo row whose visibility was never verified (#128),
        or whose GitHub identity is unconfirmed (#132 review).

        Runs sequentially (one GitHub request at a time, ``delay_seconds``
        apart) and stops at the first lookup that ends in a rate-limit or
        forbidden status, so it never burns the anonymous 60/hour quota (a
        403 that GitHub shows is a refusal for that one repository, not a
        rate limit, is recorded for the row and the pass goes on). It
        also stops when the request itself fails (status 0: timeout, DNS,
        network down), so an offline start does not spend ~30-60 s per row.
        Rows whose last check failed definitively (e.g. 404) less than
        ``retry_after_seconds`` ago are skipped, so a repo that can never be
        verified does not cost requests on every restart; ``/repo index``
        still re-checks those on demand.
        Each row is updated by its own id, so guild isolation is unchanged.

        Returns:
            Summary dict: checked, made_public, skipped_recent, stopped_on,
            and when set cleanup_failed, forbidden (rows GitHub refused with
            a permission 403) and retry_later (rows to check again later: a
            transient failure or a pending identity cleanup), and
            clone_deletions_pending (index checkouts whose deletion retry
            failed again)
        """
        # Index checkouts whose deletion failed after /repo remove: local
        # work only (no GitHub request), retried here because the heal runs
        # at startup (#132 review). Entries whose retry failed again are
        # reported (clone_deletions_pending), so the caller schedules
        # another pass instead of waiting for a restart.
        deletions = await self.retry_pending_clone_deletions()
        # Eligibility is read under the write lock: the shared connection
        # sees its own uncommitted writes, so an index that has written
        # visibility_verified but not committed yet (and may roll back) must
        # not make the heal skip the row (#132 review). The lock is released
        # before refresh_visibility, which takes it for its own write.
        async with self._write_lock:
            async with self.db.execute(
                "SELECT id, metadata_json, is_private, access_level FROM repo_index "
                "ORDER BY id"
            ) as cur:
                rows = await cur.fetchall()

        pending: List[int] = []
        skipped = 0
        for row_id, metadata_json, is_private, access_level in rows:
            meta = _parse_metadata_json(metadata_json)
            if self._heal_settled(meta, bool(is_private) or access_level != "public"):
                continue
            # A pending identity cleanup blocks the row's grants: it is
            # retried on every pass (the caller backs off), never skipped.
            if not meta.get(IDENTITY_CLEANUP_PENDING_KEY) and self._heal_backoff(
                meta, retry_after_seconds
            ):
                skipped += 1
                continue
            pending.append(row_id)

        summary: Dict[str, Any] = {
            "checked": 0, "made_public": 0, "skipped_recent": skipped, "stopped_on": None,
            "clone_deletions_pending": int(deletions.get("pending", 0) or 0),
        }
        for index, row_id in enumerate(pending):
            if index and delay_seconds:
                await asyncio.sleep(delay_seconds)
            # Read the row only now (after the pause): /repo index may have
            # verified or removed it meanwhile. Committed state only (see the
            # scan above).
            async with self._write_lock:
                repo_info = await self.get_repository_by_id(row_id)
            if repo_info is None:
                continue
            current_meta = repo_info.metadata or {}
            if self._heal_settled(current_meta, _is_restricted(repo_info)):
                continue
            try:
                updated, status = await self.refresh_visibility(repo_info)
            except OSError:
                # Cleanup before a promotion failed: the row stays restricted
                # and is retried next pass. Go on, so one stuck row does not
                # stop every later row from being checked.
                log.exception(
                    "Repository visibility heal could not clean up row %s; skipping it", row_id
                )
                summary["cleanup_failed"] = summary.get("cleanup_failed", 0) + 1
                continue
            except Exception:
                log.exception(
                    "Repository visibility heal failed on row %s; stopping the pass", row_id
                )
                summary["stopped_on"] = "error"
                break
            if status == -1:
                # Removed meanwhile: nothing left to check or count. A rate
                # limit (or failed request) its lookup hit still stops the
                # pass, with GitHub's wait (#132 review).
                request_status = getattr(status, "request_status", None)
                if (
                    request_status is not None
                    and request_status in stop_statuses
                    and not _is_permission_denied(request_status)
                ):
                    self._record_heal_stop(summary, request_status, len(pending))
                    break
                continue
            summary["checked"] += 1
            if not updated.is_private and repo_info.is_private:
                summary["made_public"] += 1
            updated_meta = updated.metadata or {}
            if updated_meta.get(IDENTITY_CLEANUP_PENDING_KEY) or (
                not self._heal_settled(updated_meta, _is_restricted(updated))
                and not self._heal_backoff(updated_meta, retry_after_seconds)
            ):
                # A transient failure (e.g. HTTP 5xx) or a cleanup that is
                # still pending: the bot runs the pass again later, so the
                # row does not stay restricted until a restart (#128 review).
                summary["retry_later"] = summary.get("retry_later", 0) + 1
            if _is_permission_denied(status):
                # GitHub refused this repository (a 403 that is not a rate
                # limit, see _github_status): the row stays restricted with a
                # definite failure recorded, and the pass goes on, so one
                # refused repository does not keep every later row
                # restricted (#132 review).
                summary["forbidden"] = summary.get("forbidden", 0) + 1
                log.warning(
                    "Repository visibility heal: GitHub refused row %s (HTTP 403, not a "
                    "rate limit); it stays restricted", row_id,
                )
                continue
            if status in stop_statuses:
                self._record_heal_stop(summary, status, len(pending))
                break
        log.info(
            "Repository visibility heal finished: %d unverified, %d skipped (recent failure), "
            "%d checked, %d made public",
            len(pending) + skipped, skipped, summary["checked"], summary["made_public"],
        )
        return summary

    @staticmethod
    def _record_heal_stop(summary: Dict[str, Any], status: int, total: int) -> None:
        """Record in the heal summary that the pass stopped on ``status``."""
        summary["stopped_on"] = int(status)
        server_wait = getattr(status, "retry_after", None)
        if server_wait is not None:
            # GitHub's Retry-After: the bot waits at least this long
            # before the next pass (#132 review).
            summary["retry_after"] = server_wait
        log.warning(
            "Repository visibility heal stopped after %d of %d rows: %s",
            summary["checked"], total,
            f"GitHub returned HTTP {int(status)}" if status else "the GitHub request failed",
        )

    async def _purge_indexed_content(self, repo_id: int, *, files: bool, docs: bool) -> None:
        """Delete a row's indexed files and symbols and/or docs (not the row)."""
        if not (files or docs):
            return
        async with self._write_tx():
            await self._purge_indexed_content_unlocked(repo_id, files=files, docs=docs)
            await self.db.commit()

    async def _purge_indexed_content_unlocked(
        self, repo_id: int, *, files: bool, docs: bool
    ) -> None:
        """As _purge_indexed_content, inside the caller's write group (no commit)."""
        if files:
            await self.db.execute(
                "DELETE FROM repo_symbols WHERE file_id IN "
                "(SELECT id FROM repo_files WHERE repo_id = ?)",
                (repo_id,),
            )
            await self.db.execute("DELETE FROM repo_files WHERE repo_id = ?", (repo_id,))
        if docs:
            await self.db.execute("DELETE FROM repo_docs WHERE repo_id = ?", (repo_id,))

    async def _clear_before_public(
        self, owner: str, repo: str, proven_sha: str, *, drop_index_clone: bool,
        still_current: Optional[Callable[[], Awaitable[bool]]] = None,
        clone_lock_held: bool = False,
    ) -> None:
        """Remove what was fetched while a row was restricted, before it turns
        public: the owner/repo GitHub-response caches (search included), the
        local-search clone, and (``drop_index_clone``) an index clone whose
        HEAD is not the proven commit. With ``drop_index_clone``, the clone
        lock is taken here unless the caller says it holds it
        (``clone_lock_held``; refresh_visibility holds it through its commit).
        ``still_current`` (see _drop_unproven_clone) keeps a stale caller
        from deleting a checkout that a newer index published.

        Fails closed: any failure raises, so the caller never makes the row
        public with restricted content left behind.

        With ``still_current`` and the clone lock held, the caller's view is
        checked before the first cleanup step: a refresh that waited for the
        lock while a rebuild published a newer generation must not clear
        the caches or search checkout made for that generation. A stale
        caller returns here with nothing removed; its own final check then
        discards its result (#132 review)."""
        if still_current is not None and clone_lock_held and not await still_current():
            log.info(
                "Skipping cleanup of %s/%s: its row changed while this check waited",
                owner, repo,
            )
            return
        try:
            await self.cache.invalidate_repo(owner, repo, strict=True)
            await self._drop_search_clone(owner, repo)
            if drop_index_clone:
                await self._drop_unproven_clone(
                    owner, repo, proven_sha, still_current=still_current,
                    clone_lock_held=clone_lock_held,
                )
        except BaseException:
            log.exception(
                "Cleanup before making %s/%s public failed; it stays restricted", owner, repo
            )
            raise

    async def _drop_search_clone(self, owner: str, repo: str) -> None:
        """Delete the local-search clones of owner/repo (RepoSearchManager):
        the current anonymous one and any legacy one."""
        cache_dir = getattr(self.cache, "cache_dir", None)
        if not isinstance(cache_dir, (str, Path)):
            return
        try:
            validate_repo_components(owner, repo)
        except ValueError:
            return
        async with search_clone_lock(owner, repo):
            # RepoSearchManager keys the anonymous checkout by the lowercased
            # owner/repo (repo_search.search_clone_path); checkouts made before
            # that, and the legacy folder, use the spelling as given. Drop both.
            candidates = [
                (SEARCH_CLONE_DIR, owner.lower(), repo.lower()),
                (SEARCH_CLONE_DIR, owner, repo),
                ("repos", owner, repo),
            ]
            seen: set = set()
            for folder, o, r in candidates:
                root = (Path(cache_dir) / folder).resolve()
                path = (Path(cache_dir) / folder / o / r).resolve()
                if path in seen:
                    continue
                seen.add(path)
                if not path.is_relative_to(root) or not path.exists():
                    continue
                await _rmtree_strict(path)
                log.info("Deleted search clone %s of %s/%s before making it public",
                         folder, o, r)

    async def _drop_unproven_clone(
        self, owner: str, repo: str, proven_sha: str,
        still_current: Optional[Callable[[], Awaitable[bool]]] = None,
        clone_lock_held: bool = False,
    ) -> None:
        """Delete the local clone unless its HEAD is the proven public commit:
        a clone pulled while the row was private may be ahead of it, and the
        local search fallback reads the clone (#128).

        ``still_current`` is checked once the clone lock is held: a rebuild
        may have held the lock and published a new checkout (and row) while
        this caller waited. When it returns False the caller's view is stale
        and the checkout is kept; the caller's own final check then discards
        its result (#132 review). ``clone_lock_held``: the caller already
        holds the clone lock (asyncio.Lock is not reentrant)."""
        lock: Any = (
            nullcontext() if clone_lock_held
            else _CLONE_LOCKS.setdefault(f"{owner}/{repo}".lower(), asyncio.Lock())
        )
        async with lock:
            if still_current is not None and not await still_current():
                log.info(
                    "Keeping the clone of %s/%s: its row changed while this check waited",
                    owner, repo,
                )
                return
            try:
                clone_path = self._safe_clone_path(owner, repo)
            except ValueError:
                return
            if not clone_path.exists():
                return
            try:
                head = (await self._get_commit_sha(clone_path)).strip().lower()
            except Exception:
                head = ""
            sha = (proven_sha or "").strip().lower()
            if sha and head.startswith(sha):
                return
            await _rmtree_strict(clone_path)
            log.info("Deleted clone of %s/%s: its HEAD is not the proven public commit", owner, repo)

    async def remove_repository(
        self, repo_id: int, delete_clone: bool = True
    ) -> Optional[str]:
        """Remove repository from index and optionally delete clone.

        Args:
            repo_id: Repository ID
            delete_clone: Whether to delete the cloned repository

        Returns:
            None when the row did not exist; otherwise what happened to the
            clone (CLONE_* constants): ``preserved`` (not asked to delete),
            ``deleted``, ``shared`` (kept: another row uses that checkout),
            ``absent`` (no clone on disk) or ``failed`` (deletion failed or
            the path was unsafe), so callers report the actual outcome.
            A deletion that fails once the row is gone is recorded and
            retried by later removals and the startup heal (see
            retry_pending_clone_deletions).
        """
        # Earlier removals whose checkout could not be deleted: retried
        # first, before this removal takes its own clone lock (each retry
        # takes the lock of the checkout it deletes; no two clone locks are
        # ever held at once).
        await self.retry_pending_clone_deletions()
        repo_info = await self.get_repository_by_id(repo_id)
        if not repo_info:
            return None

        log.info(f"Removing repository: {repo_info.repo_url}")
        owner, name = repo_info.repo_owner, repo_info.repo_name
        # Same lock as cloning and indexing (#128): the delete waits for a
        # running index, which would otherwise re-create the row it re-reads,
        # and a clone is never deleted while it is in use.
        lock = _CLONE_LOCKS.setdefault(f"{owner}/{name}".lower(), asyncio.Lock())
        async with lock:
            # Re-read the row under the lock: a concurrent /repo remove of the
            # same row may have deleted it (and queued a failed checkout
            # deletion) while this one waited. Such a request no longer owns
            # the removal, so it changes nothing: it must not clear that
            # queued retry, nor report the checkout it did not touch (ops
            # #177).
            async with self.db.execute(
                "SELECT 1 FROM repo_index WHERE id = ?", (repo_id,)
            ) as cur:
                if await cur.fetchone() is None:
                    return None
            if not delete_clone:
                # Asked to keep the checkout: a deletion queued for it by an
                # earlier removal must not delete it later. Cleared before the
                # row goes, under this clone lock (the retry takes it too); if
                # the ledger cannot be cleared, the row stays and the removal
                # fails, rather than report "preserved" for a checkout a later
                # retry would delete (ops #145).
                await self._unqueue_checkout_deletion(owner, name)
            # Delete from database (CASCADE will handle related tables)
            async with self._write_tx():
                deleted = await self.db.execute(
                    "DELETE FROM repo_index WHERE id = ?", (repo_id,)
                )
                if deleted.rowcount == 0:
                    # Gone since the recheck above (not expected: every
                    # remover of this row takes this clone lock).
                    return None
                # aiosqlite runs the commit in its worker thread, so a
                # cancellation that arrives while it is queued does not stop
                # it. Learn its outcome (under the clone lock): a committed
                # removal records its checkout for the deletion retry before
                # the cancellation propagates, or no later /repo remove would
                # find a row to remove it by; a rolled-back one leaves the
                # checkout in place (#132 review).
                commit = asyncio.ensure_future(self.db.commit())
                try:
                    await asyncio.shield(commit)
                except asyncio.CancelledError:
                    if delete_clone and await _settled_ok(commit):
                        await self._record_pending_clone_deletion_drained(owner, name)
                    raise

            if not delete_clone:
                return CLONE_PRESERVED
            try:
                clone_path = self._safe_clone_path(owner, name)
            except ValueError as e:
                log.warning(f"Skipping clone deletion for unsafe path: {e}")
                # Nothing is queued for an unsafe path: CLONE_FAILED means a
                # retry is recorded (#132 review).
                return CLONE_FAILED_UNQUEUED
            if not clone_path.exists():
                return CLONE_ABSENT
            try:
                in_use = await self._checkout_in_use(owner, name, clone_path)
            except BaseException:
                # Cancelled, or the sharing check failed (e.g. a database
                # error): the row is gone, so the retry settles the checkout,
                # re-checking first whether a remaining row uses it (#132
                # review).
                await self._record_pending_clone_deletion_drained(owner, name)
                raise
            if in_use:
                log.info(f"Kept clone {clone_path}: another guild still indexes it")
                return CLONE_SHARED
            try:
                await _rmtree_strict(clone_path)
                log.info(f"Deleted clone: {clone_path}")
                return CLONE_DELETED
            except BaseException as e:
                # The row is already gone, so repeating /repo remove would
                # find nothing to remove: record the checkout for a later
                # retry instead (no access is restored) (#132 review).
                queued = await self._record_pending_clone_deletion_drained(owner, name)
                if not isinstance(e, OSError):
                    raise
                if not queued:
                    # Neither a repeated removal (no row) nor the retry (no
                    # ledger entry) can find it: say so (#132 review).
                    log.error(
                        f"Failed to delete clone {clone_path}: {e}; its retry "
                        "could not be recorded, so it must be deleted by hand"
                    )
                    return CLONE_FAILED_UNQUEUED
                log.error(
                    f"Failed to delete clone {clone_path}: {e}; "
                    "it is retried on the next removal or restart"
                )
                return CLONE_FAILED

    async def _unqueue_checkout_deletion(self, owner: str, name: str) -> None:
        """Drop every pending-deletion entry naming owner/name's checkout
        (any spelling that resolves to the same directory). Raises
        RepoRemovalBlocked when the ledger cannot be read or written.
        Caller holds the owner/name clone lock (ops #145)."""
        try:
            clone_path = self._safe_clone_path(owner, name)
        except ValueError:
            return

        def drop() -> None:
            entries = self._read_pending_clone_deletions()
            keep = []
            for e_owner, e_name in entries:
                try:
                    same = (e_owner, e_name) == (owner, name) or _same_checkout(
                        clone_path, self._safe_clone_path(e_owner, e_name)
                    )
                except ValueError:
                    same = False
                if not same:
                    keep.append((e_owner, e_name))
            if len(keep) != len(entries):
                self._write_pending_clone_deletions(keep)

        try:
            async with _PENDING_DELETIONS_LOCK:
                await _to_thread_drained(drop)
        except Exception as e:
            log.error(
                "Could not clear the queued deletion of %s/%s's checkout: %s",
                owner, name, e,
            )
            raise RepoRemovalBlocked(
                f"{owner}/{name} was not removed: its checkout is queued for "
                "deletion and the queue could not be updated, so keeping it "
                "could not be guaranteed. Try again, or remove it with "
                "delete_clone:True."
            ) from e

    async def _checkout_in_use(self, owner: str, name: str, clone_path: Path) -> bool:
        """Whether a repo_index row still uses the checkout at clone_path.

        The clone path is per owner/repo as spelled, not per guild. Rows are
        found case-insensitively (they share one clone lock), then compared
        by the checkout path each actually uses, so on a case-sensitive
        filesystem another spelling's separate checkout does not keep this
        one alive (#132 review). Caller holds the owner/name clone lock."""
        async with self.db.execute(
            "SELECT repo_owner, repo_name FROM repo_index "
            "WHERE lower(repo_owner) = lower(?) AND lower(repo_name) = lower(?)",
            (owner, name),
        ) as cur:
            others = await cur.fetchall()
        for other_owner, other_name in others:
            try:
                other_path = self._safe_clone_path(other_owner, other_name)
            except ValueError:
                continue
            if _same_checkout(clone_path, other_path):
                return True
        return False

    def _pending_deletions_file(self) -> Path:
        """The JSON list of index checkouts whose deletion failed after their
        row was removed. Inside the clone root under a name no owner can
        have (owners never start with a dot)."""
        return self.clone_dir / PENDING_CLONE_DELETIONS_FILE

    def _read_pending_clone_deletions(self) -> List[Tuple[str, str]]:
        """The recorded entries; [] only when there is no ledger. A ledger
        that cannot be read (I/O error, bad JSON, not a list) raises
        PendingLedgerUnreadable: treating it as empty would let the next
        update overwrite the entries it holds, and the heal would report
        nothing pending (#132 review)."""
        try:
            raw = json.loads(self._pending_deletions_file().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except Exception as e:
            raise PendingLedgerUnreadable(f"pending clone deletions unreadable: {e}") from e
        if not isinstance(raw, list):
            raise PendingLedgerUnreadable("pending clone deletions: not a JSON list")
        entries: List[Tuple[str, str]] = []
        for item in raw:
            if (
                isinstance(item, dict)
                and isinstance(item.get("owner"), str)
                and isinstance(item.get("repo"), str)
                and (item["owner"], item["repo"]) not in entries
            ):
                entries.append((item["owner"], item["repo"]))
        return entries

    def _write_pending_clone_deletions(self, entries: List[Tuple[str, str]]) -> None:
        path = self._pending_deletions_file()
        if not entries:
            path.unlink(missing_ok=True)
            return
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(
            json.dumps([{"owner": o, "repo": r} for o, r in entries]), encoding="utf-8"
        )
        os.replace(tmp, path)

    def _update_pending_clone_deletions(
        self, add: Optional[Tuple[str, str]] = None,
        remove: Optional[Tuple[str, str]] = None,
    ) -> None:
        """One read-modify-write of the ledger (blocking: run it in a
        worker while holding _PENDING_DELETIONS_LOCK)."""
        entries = self._read_pending_clone_deletions()
        changed = False
        if add is not None and add not in entries:
            entries.append(add)
            changed = True
        if remove is not None and remove in entries:
            entries.remove(remove)
            changed = True
        if changed:
            self._write_pending_clone_deletions(entries)

    async def _add_pending_clone_deletion(self, owner: str, name: str) -> bool:
        """Record owner/name's checkout for a later deletion retry; True when
        recorded. Logged, never raised: the caller's own outcome is the one
        reported. The file
        I/O runs in a worker (drained on cancellation) under the ledger
        lock, so a stalled volume does not stall the event loop and
        concurrent updates do not lose entries (#132 review)."""
        try:
            async with _PENDING_DELETIONS_LOCK:
                await _to_thread_drained(
                    self._update_pending_clone_deletions, (owner, name), None
                )
            return True
        except Exception as e:
            log.error("Could not record %s/%s for a clone deletion retry: %s", owner, name, e)
            return False

    async def _record_pending_clone_deletion_drained(self, owner: str, name: str) -> bool:
        """_add_pending_clone_deletion for a caller that is being cancelled:
        the record is completed even if further cancellations arrive. True
        when the retry was recorded. A cancellation that arrived while the
        record was written is re-raised once it is done, so the caller does
        not report an ordinary outcome after being cancelled (#132 review)."""
        fut = asyncio.ensure_future(self._add_pending_clone_deletion(owner, name))
        cancelled = False
        while not fut.done():
            try:
                await asyncio.shield(fut)
            except asyncio.CancelledError:
                cancelled = True
            except BaseException:
                break
        if cancelled:
            raise asyncio.CancelledError()
        return not fut.cancelled() and fut.exception() is None and fut.result() is True

    async def retry_pending_clone_deletions(self) -> Dict[str, int]:
        """Retry deleting index checkouts whose removal failed earlier (#132
        review). Each one is rechecked under its clone lock: an entry whose
        checkout is gone, or that a repo_index row uses again (indexed anew
        since), is dropped without deleting anything; a failure stays
        recorded for the next retry. Never raises (except cancellation).

        Returns: counts of deleted, dropped and still pending entries."""
        result = {"deleted": 0, "dropped": 0, "pending": 0}
        try:
            async with _PENDING_DELETIONS_LOCK:
                entries = await _to_thread_drained(self._read_pending_clone_deletions)
        except PendingLedgerUnreadable as e:
            # The ledger is kept as it is; report it pending, so the heal
            # schedules another pass that reads it again (#132 review).
            log.error("Could not read the pending clone deletions: %s", e)
            result["pending"] = 1
            return result
        for owner, name in entries:
            done = True
            lock = _CLONE_LOCKS.setdefault(f"{owner}/{name}".lower(), asyncio.Lock())
            async with lock:
                # Re-read under the clone lock (ledger lock inside it, as the
                # clear below takes it): another pass (the startup heal, or
                # remove_repository) may have handled this entry since the
                # snapshot, and a checkout made and kept meanwhile
                # (delete_clone=False) must not be deleted by a stale entry.
                # An unreadable ledger keeps the entry pending (#132 review).
                try:
                    async with _PENDING_DELETIONS_LOCK:
                        current = await _to_thread_drained(self._read_pending_clone_deletions)
                except PendingLedgerUnreadable as e:
                    log.error("Could not re-read the pending clone deletions: %s", e)
                    result["pending"] += 1
                    continue
                if (owner, name) not in current:
                    continue
                try:
                    clone_path = self._safe_clone_path(owner, name)
                except ValueError:
                    clone_path = None
                try:
                    if clone_path is None or not clone_path.exists():
                        result["dropped"] += 1
                    elif await self._checkout_in_use(owner, name, clone_path):
                        log.info(
                            "Not deleting %s: a repository row uses it again", clone_path
                        )
                        result["dropped"] += 1
                    else:
                        await _rmtree_strict(clone_path)
                        log.info("Deleted clone %s (retried after a failed removal)", clone_path)
                        result["deleted"] += 1
                except Exception as e:
                    done = False
                    result["pending"] += 1
                    log.warning("Retrying the deletion of %s/%s failed: %s", owner, name, e)
                # The entry is cleared before the clone lock is released
                # (clone lock, then ledger lock, as removals record it): a
                # removal that fails to delete a new checkout of the same
                # repository meanwhile records its own entry after this
                # one is gone, never into an entry about to be cleared
                # (#132 review).
                if done:
                    try:
                        async with _PENDING_DELETIONS_LOCK:
                            await _to_thread_drained(
                                self._update_pending_clone_deletions, None, (owner, name)
                            )
                    except Exception as e:
                        # The entry is still on disk: report it pending, so
                        # the heal schedules another pass, which clears it
                        # (#132 review).
                        result["pending"] += 1
                        log.error("Could not update the pending clone deletions: %s", e)
        return result


    # ========================================================================
    # Database Queries
    # ========================================================================

    async def get_repository(
        self, repo_url: str, guild_id: Optional[str] = None
    ) -> Optional[RepositoryInfo]:
        """Get repository by URL and guild ID.

        Args:
            repo_url: Repository URL
            guild_id: Guild ID (None for global)

        Returns:
            RepositoryInfo or None if not found
        """
        cursor = await self.db.execute(
            "SELECT * FROM repo_index WHERE repo_url = ? AND guild_id IS ?",
            (repo_url, guild_id)
        )
        row = await cursor.fetchone()
        return self._row_to_repo_info(row) if row else None

    async def _resolve_repository(
        self, repo_url: str, guild_id: Optional[str] = None
    ) -> Optional[RepositoryInfo]:
        """The guild's row for repo_url, resolved as
        Storage.get_repository_by_url does: the exact stored URL first, else
        the one row whose URL matches case-insensitively (GitHub names are
        case-insensitive). Several case-insensitive matches (legacy rows
        differing only in case) and no exact one raise ValueError: none is
        guessed, the exact stored spelling is required (#132 review).
        """
        row = await self.get_repository(repo_url, guild_id)
        if row is not None:
            return row
        cursor = await self.db.execute(
            "SELECT * FROM repo_index WHERE lower(repo_url) = lower(?) AND guild_id IS ? "
            "ORDER BY id LIMIT 2",
            (repo_url, guild_id),
        )
        rows = await cursor.fetchall()
        if not rows:
            return None
        if len(rows) > 1:
            raise RepoUserError(
                "Several indexed repositories match this name in different letter "
                "case; use the exact spelling shown by /repo list."
            )
        return self._row_to_repo_info(rows[0])

    async def get_repository_by_id(self, repo_id: int) -> Optional[RepositoryInfo]:
        """Get repository by ID.

        Args:
            repo_id: Repository ID

        Returns:
            RepositoryInfo or None if not found
        """
        cursor = await self.db.execute(
            "SELECT * FROM repo_index WHERE id = ?", (repo_id,)
        )
        row = await cursor.fetchone()
        return self._row_to_repo_info(row) if row else None

    async def list_repositories(
        self, guild_id: Optional[str] = None
    ) -> List[RepositoryInfo]:
        """List the repositories of one guild, or the global ones.

        Args:
            guild_id: Guild ID; None lists only the global rows

        Returns:
            List of RepositoryInfo
        """
        # None lists only the global rows, never every guild's.
        cursor = await self.db.execute(
            "SELECT * FROM repo_index WHERE guild_id IS ? ORDER BY indexed_at DESC",
            (str(guild_id) if guild_id else None,)
        )
        rows = await cursor.fetchall()
        return [self._row_to_repo_info(row) for row in rows]

    async def search_symbols(
        self,
        repo_id: int,
        symbol_name: Optional[str] = None,
        symbol_type: Optional[str] = None,
        limit: int = 100,
        commit_sha: Optional[str] = None,
        require_public: bool = False,
        *,
        bind_row: bool = False,
        github_id: Optional[int] = None,
        visibility_version: Optional[str] = None,
    ) -> List[SymbolInfo]:
        """Search symbols in a repository.

        Args:
            repo_id: Repository ID
            symbol_name: Symbol name pattern (% for wildcard)
            symbol_type: Symbol type filter
            limit: Maximum results
            commit_sha: Only return symbols while the row still names this
                commit (the one the caller authorized against)
            require_public: Only return symbols while the row is public
            bind_row: Only return symbols while the row's recorded GitHub
                id is ``github_id`` and its visibility version is
                ``visibility_version`` (None matches an absent value), the
                values the caller authorized against

        The row conditions are part of the same SELECT, so they and the
        symbols come from one database snapshot. Every index rebuild and
        visibility change writes a new visibility version, so with
        ``bind_row`` a rebuild or re-identification that commits between the
        caller's authorization and this read returns nothing, even when the
        new content has the same commit SHA (a fork with identical history,
        say). ``commit_sha`` alone only catches a rebuild at another commit
        (#128, #132 review).

        Returns:
            List of SymbolInfo, each with its ``file_path`` from the same
            SELECT (a purge between two reads cannot leave a symbol without
            its path) (#132 review)
        """
        query = """
        SELECT s.*, f.file_path FROM repo_symbols s
        JOIN repo_files f ON s.file_id = f.id
        JOIN repo_index ri ON ri.id = f.repo_id
        WHERE f.repo_id = ?
        """
        params: List[Any] = [repo_id]
        if commit_sha is not None:
            query += " AND ri.commit_sha = ?"
            params.append(commit_sha)
        if require_public:
            query += " AND ri.is_private = 0 AND ri.access_level = 'public'"
        if bind_row:
            row_meta = (
                "(CASE WHEN json_valid(ri.metadata_json) AND json_type(ri.metadata_json) = 'object' "
                "THEN json_extract(ri.metadata_json, '{path}') END)"
            )
            query += f" AND {row_meta.format(path='$.id')} IS ?"
            query += f" AND {row_meta.format(path='$.visibility_version')} IS ?"
            params.append(github_id if _is_github_id(github_id) else None)
            params.append(visibility_version)

        if symbol_name:
            query += " AND s.symbol_name LIKE ?"
            params.append(f"%{symbol_name}%")

        if symbol_type:
            query += " AND s.symbol_type = ?"
            params.append(symbol_type)

        query += " ORDER BY s.symbol_name LIMIT ?"
        params.append(limit)

        cursor = await self.db.execute(query, params)
        rows = await cursor.fetchall()
        symbols = []
        for row in rows:
            symbol = self._row_to_symbol_info(row)
            symbol.file_path = row[-1]
            symbols.append(symbol)
        return symbols

    async def get_file_symbols(self, file_id: int) -> List[SymbolInfo]:
        """Get all symbols in a file.

        Args:
            file_id: File ID

        Returns:
            List of SymbolInfo
        """
        cursor = await self.db.execute(
            "SELECT * FROM repo_symbols WHERE file_id = ? ORDER BY line_start",
            (file_id,)
        )
        rows = await cursor.fetchall()
        return [self._row_to_symbol_info(row) for row in rows]

    async def get_repository_files(
        self, repo_id: int, file_type: Optional[str] = None
    ) -> List[FileInfo]:
        """Get all files in a repository.

        Args:
            repo_id: Repository ID
            file_type: Optional file type filter

        Returns:
            List of FileInfo
        """
        if file_type:
            cursor = await self.db.execute(
                "SELECT * FROM repo_files WHERE repo_id = ? AND file_type = ? ORDER BY file_path",
                (repo_id, file_type)
            )
        else:
            cursor = await self.db.execute(
                "SELECT * FROM repo_files WHERE repo_id = ? ORDER BY file_path",
                (repo_id,)
            )
        rows = await cursor.fetchall()
        return [self._row_to_file_info(row) for row in rows]

    # ========================================================================
    # Helper Methods
    # ========================================================================

    def _parse_repo_url(self, repo_url: str) -> Tuple[str, str]:
        """Parse repository URL into (owner, repo) tuple.

        Args:
            repo_url: GitHub URL or owner/repo format

        Returns:
            (owner, repo) tuple

        Raises:
            ValueError: Invalid format
        """
        # Handle full GitHub URL. Scheme and host are case-insensitive, as
        # Storage.get_repository_by_url (validate_repo_url) reads them, so a
        # reference that finds the row also rebuilds it (#132 review).
        # Surrounding whitespace and one trailing slash are accepted in both
        # forms, as Storage.get_repository_by_url accepts them; a subpage
        # (owner/repo/tree/main) is still rejected (#132 review).
        repo_url = (repo_url or "").strip()
        match = re.match(
            r"https?://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$", repo_url, re.IGNORECASE
        )
        if not match:
            # Handle owner/repo format
            match = re.match(r"^([^/\s]+)/([^/\s]+)/?$", repo_url)
        if not match:
            raise RepoUserError(
                "Invalid repository URL: use owner/repo or https://github.com/owner/repo."
            )

        owner, repo = match.group(1), match.group(2)
        validate_repo_components(owner, repo)
        return owner, repo

    def _safe_clone_path(self, owner: str, repo: str) -> Path:
        """Build the clone path for owner/repo, verifying containment.

        Args:
            owner: Repository owner
            repo: Repository name

        Returns:
            Path under the configured clone root

        Raises:
            ValueError: Invalid components or path escaping the clone root
        """
        validate_repo_components(owner, repo)
        root = self.clone_dir.resolve()
        clone_path = self.clone_dir / owner / repo
        if not clone_path.resolve().is_relative_to(root):
            raise ValueError(f"Clone path escapes clone root: {clone_path}")
        return clone_path

    def _checkout_github_id(self, clone_path: Path) -> Optional[int]:
        """The GitHub repository id recorded for this checkout, or None when
        none was recorded or it cannot be read (identity unknown)."""
        try:
            text = (clone_path / ".git" / CHECKOUT_ID_FILE).read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            return None
        return int(text) if re.fullmatch(r"[1-9][0-9]{0,19}", text) else None

    def _record_checkout_github_id(self, clone_path: Path, gh_id: int) -> None:
        """Record which GitHub repository this checkout belongs to. A failure
        is logged, not raised: the next index finds no id and re-clones."""
        marker = clone_path / ".git" / CHECKOUT_ID_FILE
        try:
            marker.write_text(f"{gh_id}\n", encoding="ascii")
        except OSError as e:
            log.warning("Could not record the GitHub id of %s: %s", clone_path, e)
            try:
                marker.unlink(missing_ok=True)
            except OSError:
                pass

    async def _discard_clone(self, owner: str, repo: str) -> None:
        """Delete owner/repo's index clone, logging (not raising) a failure,
        so the caller's own error is the one that propagates."""
        try:
            clone_path = self._safe_clone_path(owner, repo)
            if clone_path.exists():
                await _rmtree_strict(clone_path)
        except Exception as e:
            log.error("Could not discard the clone of %s/%s: %s", owner, repo, e)

    async def _verify_clone_origin(self, clone_path: Path, owner: str, repo: str) -> bool:
        """Check that an existing clone's origin remote matches owner/repo."""
        if not (clone_path / ".git").is_dir():
            return False
        try:
            # Off the event loop. The anonymous environment drops GIT_DIR,
            # GIT_WORK_TREE and the like, which would otherwise point the
            # check at another repository (#128 review).
            rc, out, _err = await _run_git(
                ["-C", str(clone_path), "remote", "get-url", "origin"],
                timeout=30, anonymous=True,
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning(f"Failed to read origin remote for {clone_path}: {e}")
            return False
        if rc != 0:
            return False
        origin = out.strip()
        expected = re.compile(
            rf"^https://(?:[^@/]+@)?github\.com/{re.escape(owner)}/{re.escape(repo)}(?:\.git)?/?$",
            re.IGNORECASE
        )
        return bool(expected.match(origin))

    async def _clone_repository(self, owner: str, repo: str, token: Optional[str] = None) -> Path:
        """Clone (or reuse) a repository, one clone per repo at a time.

        Two /repo index calls for the same repo used to race: the second saw
        the first's half-written directory and indexed it as complete.
        """
        lock = _CLONE_LOCKS.setdefault(f"{owner}/{repo}".lower(), asyncio.Lock())
        async with lock:
            return await self._clone_repository_unlocked(owner, repo, token)

    async def _clone_repository_unlocked(
        self, owner: str, repo: str, token: Optional[str] = None
    ) -> Path:
        """Clone repository using git.

        The token reaches git through environment variables (never the clone
        URL, which git would save in .git/config, nor the command line), and
        git runs without blocking the event loop (#28).

        Args:
            owner: Repository owner
            repo: Repository name
            token: Optional GitHub token for private repos

        Returns:
            Path to cloned repository

        Raises:
            RuntimeError: Clone failed, with a message fit to show the user
        """
        if not token:
            from app.github_issues import resolve_github_token
            token = resolve_github_token(f"{owner}/{repo}")

        clone_path = self._safe_clone_path(owner, repo)
        clone_path.parent.mkdir(parents=True, exist_ok=True)

        if clone_path.exists():
            if await self._verify_clone_origin(clone_path, owner, repo):
                log.info(f"Repository already cloned: {clone_path}")
                await self._scrub_origin(clone_path, owner, repo)
                return clone_path
            log.warning(
                f"Existing clone at {clone_path} does not match "
                f"{owner}/{repo}; recloning"
            )
            # In a worker thread: a large checkout takes seconds to delete,
            # and the loop serves every guild (ChatMaster-ops issue 139).
            await _rmtree_strict(clone_path)

        await self._clone_into(owner, repo, clone_path, token)
        log.info(f"Clone successful: {clone_path}")
        return clone_path

    async def _clone_into(
        self, owner: str, repo: str, clone_path: Path, token: Optional[str]
    ) -> None:
        """git clone owner/repo into clone_path (which must not exist), with
        the anonymous retry for a refused token. Raises RuntimeError with a
        message fit to show the user; a failed attempt leaves no directory."""
        repo_url = f"https://github.com/{owner}/{repo}.git"
        log.info(f"Cloning repository: {repo_url} (token: {'yes' if token else 'no'})")
        # No token: run anonymously, so git cannot fall back to the host's
        # credential helpers (e.g. a deploy PAT) and clone a private repo.
        rc, err = await self._git_clone_once(
            owner, repo, repo_url, clone_path, token, anonymous=not token
        )
        if rc != 0 and token and _git_access_denied(err):
            # #128: a stale or unauthorized token (e.g. GITHUB_TOKEN_PE for a
            # third-party owner) makes GitHub refuse even a public repository.
            # Retry once with no token at all; a private repo still fails.
            log.warning(
                f"Git clone of {owner}/{repo} was refused with the GitHub token; "
                "retrying without a token"
            )
            anon_rc, anon_err = await self._git_clone_once(
                owner, repo, repo_url, clone_path, None, anonymous=True
            )
            if anon_rc == 0:
                rc = 0
            else:
                log.error(
                    f"Git clone of {owner}/{repo} without a token also failed: "
                    f"{_redact(anon_err, token).strip()[:500]}"
                )
        if rc != 0:
            err = _redact(err, token)
            log.error(f"Git clone of {owner}/{repo} failed: {err.strip()[:500]}")
            message = _clone_failure_message(owner, repo, err, bool(token))
            if message.startswith(_CLONE_FAILED_PREFIX):
                # Raw git output can name a server path: the reply names
                # only the type, and the log keeps the detail (#142).
                raise RuntimeError(message)
            raise RepoIndexError(message)

    async def _reclone_replacing(
        self, owner: str, repo: str, token: Optional[str] = None
    ) -> Path:
        """Clone owner/repo afresh and only then replace the checkout on disk
        (ops #145): when the clone fails, the existing checkout, which another
        row may use, stays as it was. Caller holds the owner/repo clone lock.

        The new clone is made in a staging directory inside the clone root
        (same filesystem, so the swap is two renames) under a name no owner
        can have (owners never start with a dot)."""
        if not token:
            from app.github_issues import resolve_github_token
            token = resolve_github_token(f"{owner}/{repo}")
        clone_path = self._safe_clone_path(owner, repo)
        staging = self.clone_dir / RECLONE_STAGING_DIR / uuid.uuid4().hex
        staging.mkdir(parents=True, exist_ok=False)
        fresh, old = staging / "new", staging / "old"
        keep_staging = False
        try:
            await self._clone_into(owner, repo, fresh, token)
            clone_path.parent.mkdir(parents=True, exist_ok=True)
            if clone_path.exists():
                await _to_thread_drained(os.replace, clone_path, old)
            await _to_thread_drained(os.replace, fresh, clone_path)
        finally:
            # Decided from what is on disk, not from how far the code got: a
            # cancellation can land after a rename finished but before the
            # next line runs (PR 99 review). If the old checkout was moved
            # aside and nothing replaced it, put it back (a plain rename,
            # done here so no cancellation can interrupt it); if even that
            # fails, keep the staging directory rather than delete the only
            # copy.
            if old.exists() and not clone_path.exists():
                try:
                    os.replace(old, clone_path)
                except OSError as e:
                    keep_staging = True
                    log.error(
                        "Could not restore the checkout %s after a failed swap: %s",
                        clone_path, e,
                    )
            if keep_staging:
                log.error("Left the reclone staging directory %s in place: it holds the old checkout", staging)
            else:
                try:
                    await _rmtree_strict(staging)
                except Exception as e:
                    log.warning("Could not remove the reclone staging directory %s: %s", staging, e)
        log.info(f"Clone replaced: {clone_path}")
        return clone_path

    async def _reset_worktree(self, clone_path: Path, owner: str, repo: str) -> None:
        """Make a checkout's working tree match its HEAD exactly: tracked
        files restored, untracked and ignored files removed, and every
        submodule directory emptied (a submodule's files are another
        repository's, not blobs of this commit, and reset/clean leave an
        initialized one untouched). Local only (no network, no
        credentials). Raises RuntimeError on failure."""
        outputs = []
        for args in (
            ["reset", "--hard", "--quiet", "HEAD"],
            ["clean", "-ffdxq"],
            ["ls-files", "--stage", "-z"],
        ):
            rc, out, err = await _run_git(
                ["-C", str(clone_path), *args], timeout=120, anonymous=True,
                # Exact path bytes: a lossily decoded (non-UTF-8) gitlink path
                # would name another directory and leave the submodule's files
                # in place (#128 review).
                stdout_errors="surrogateescape",
            )
            if rc != 0:
                log.error(f"git {args[0]} in the {owner}/{repo} checkout failed: {err.strip()[:500]}")
                raise RepoIndexError(
                    f"Could not reset the checkout of {owner}/{repo}; nothing was indexed"
                )
            outputs.append(out)
        root = clone_path.resolve()
        for entry in outputs[-1].split("\0"):
            # "<mode> <object> <stage>\t<path>"; 160000 is a gitlink (submodule)
            meta, _, rel = entry.partition("\t")
            if not rel or not meta.startswith("160000 "):
                continue
            try:
                target = clone_path / rel
                if target.is_symlink() or not target.is_dir():
                    continue
                if not target.resolve().is_relative_to(root):
                    continue
                await _rmtree_strict(target)
                target.mkdir()
            except (OSError, UnicodeError) as e:
                # Includes a path this OS cannot represent: fail closed
                # rather than skip a submodule that may hold files.
                log.error(f"Could not empty submodule {rel!r} of the {owner}/{repo} checkout: {e}")
                raise RepoIndexError(
                    f"Could not reset the checkout of {owner}/{repo}; nothing was indexed"
                ) from e

    async def _git_clone_once(
        self, owner: str, repo: str, repo_url: str, clone_path: Path, token: Optional[str],
        anonymous: bool = False,
    ) -> Tuple[int, str]:
        """One ``git clone`` attempt. Returns (rc, stderr); on failure the
        partial directory is removed. The token only ever goes to github.com
        (see _git_env); a timeout raises RuntimeError."""
        try:
            rc, _out, err = await _run_git(
                ["clone", "--depth=1", repo_url, str(clone_path)], token=token, timeout=300,
                **({"anonymous": True} if anonymous else {}),
            )
        except asyncio.TimeoutError:
            await _to_thread_drained(_remove_partial_clone, clone_path)
            log.error(f"Git clone of {owner}/{repo} timed out (300s)")
            raise RepoIndexError("Git clone timed out (300s)")
        except BaseException:
            await _to_thread_drained(_remove_partial_clone, clone_path)
            raise
        if rc != 0:
            await _to_thread_drained(_remove_partial_clone, clone_path)
        return rc, err

    async def _scrub_origin(self, clone_path: Path, owner: str, repo: str) -> None:
        """Reset origin to the plain URL. Clones made before #28 stored the
        token in it (https://TOKEN@github.com/...), on disk in .git/config."""
        try:
            rc, _out, err = await _run_git(
                ["-C", str(clone_path), "remote", "set-url", "origin",
                 f"https://github.com/{owner}/{repo}.git"],
                timeout=30,
            )
        except Exception as e:
            log.warning(f"Could not reset origin URL for {clone_path}: {e}")
            return
        if rc != 0:
            log.warning(
                f"Could not reset origin URL for {clone_path}: {_redact(err, None).strip()[:200]}"
            )

    async def _pull_repository(
        self,
        clone_path: Path,
        owner: Optional[str] = None,
        repo: Optional[str] = None,
        *,
        token: Optional[str] = None,
    ) -> None:
        """Pull latest changes in cloned repository.

        Args:
            clone_path: Path to repository
            owner, repo: When given, the repo's token is used, so private
                repos can be pulled after the origin URL no longer holds it

        Raises:
            RuntimeError: Pull failed
        """
        log.info(f"Pulling latest changes: {clone_path}")
        if owner and repo:
            await self._scrub_origin(clone_path, owner, repo)
            if not token:
                from app.github_issues import resolve_github_token
                token = resolve_github_token(f"{owner}/{repo}")
        rc, err = await self._git_pull_once(clone_path, token, anonymous=not token)
        if rc != 0 and token and _git_access_denied(err):
            # #128: same stale-token case as cloning; a public repo pulls
            # fine without one.
            log.warning(
                f"Git pull refused with the GitHub token; retrying without a token: {clone_path}"
            )
            anon_rc, _anon_err = await self._git_pull_once(clone_path, None, anonymous=True)
            if anon_rc == 0:
                rc = 0
        if rc != 0:
            err = _redact(err, token).strip()[:300]
            log.error(f"Git pull failed for {clone_path}: {err}")
            raise RuntimeError(f"Git pull failed: {err}")
        log.info("Pull successful")

    async def _git_pull_once(
        self, clone_path: Path, token: Optional[str], anonymous: bool = False
    ) -> Tuple[int, str]:
        """One ``git pull`` attempt. Returns (rc, stderr)."""
        try:
            rc, _out, err = await _run_git(
                ["-C", str(clone_path), "pull"], token=token, timeout=60,
                **({"anonymous": True} if anonymous else {}),
            )
        except asyncio.TimeoutError:
            log.error(f"Git pull timed out (60s): {clone_path}")
            raise RepoIndexError("Git pull timed out (60s)")
        return rc, err

    async def _get_commit_sha(self, clone_path: Path) -> str:
        """Get current commit SHA of repository.

        Args:
            clone_path: Path to repository

        Returns:
            Commit SHA string
        """
        _rc, out, _err = await _run_git(["-C", str(clone_path), "rev-parse", "HEAD"], timeout=30)
        return out.strip()

    async def _fetch_repo_metadata(
        self, owner: str, repo: str, token: Optional[str] = None, use_cache: bool = True
    ) -> Dict[str, Any]:
        """Fetch repository metadata from GitHub API.

        Uses the same authenticated identity as the clone so the reported
        visibility matches what that identity can actually see. When
        visibility cannot be determined, the repository is treated as
        private (fail closed).

        Args:
            owner: Repository owner
            repo: Repository name
            token: GitHub token used for the clone (falls back to GITHUB_TOKEN)

        Returns:
            Metadata dictionary
        """
        metadata, _status = await self._fetch_repo_metadata_with_status(
            owner, repo, token, use_cache=use_cache
        )
        return metadata

    async def _get_repo_json(
        self, owner: str, repo: str, headers: Dict[str, str]
    ) -> Tuple[Optional[Dict[str, Any]], int]:
        """GET /repos/{owner}/{repo}. Returns (json on HTTP 200 else None, status).

        Status is 0 when the request itself failed (timeout, DNS, ...).
        """
        import aiohttp

        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"https://api.github.com/repos/{owner}/{repo}",
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=30),
                ) as response:
                    if response.status != 200:
                        return None, await _github_status(response)
                    try:
                        return await response.json(), 200
                    except (aiohttp.ContentTypeError, ValueError, RecursionError) as e:
                        # The server answered: keep its status, so a bad body
                        # is not mistaken for a transport failure (status 0,
                        # which stops the heal and skips the anonymous retry).
                        log.warning(f"Unreadable GitHub metadata for {owner}/{repo}: {e}")
                        return None, response.status
        except Exception as e:
            log.warning(f"GitHub metadata request for {owner}/{repo} failed: {e}")
            return None, 0

    @staticmethod
    def _anonymous_confirms_public(owner: str, repo: str, data: Any) -> bool:
        """Fail-closed check of an anonymous HTTP 200 body: an anonymous caller
        can only see public repos, so it proves "public" only when the body is
        an object whose ``private`` is exactly ``False``."""
        if isinstance(data, dict) and data.get("private") is False:
            return True
        log.warning(
            f"Anonymous GitHub metadata for {owner}/{repo} did not confirm "
            "a public repository; treating it as private"
        )
        return False

    async def _fetch_repo_metadata_with_status(
        self, owner: str, repo: str, token: Optional[str] = None, use_cache: bool = True
    ) -> Tuple[Dict[str, Any], int]:
        """Fetch repository metadata and the final HTTP status of the lookup.

        Proof policy for "public" (#132 review); anything else leaves the
        repository private and unverified:

        - With a token: the token's lookup must say ``"private": false`` and
          an anonymous lookup must say so too, both naming the same valid
          numeric GitHub id. When the token's lookup fails (expired token,
          rate limit, outage, a malformed body) there is no anonymous
          fallback: one anonymous answer cannot be checked against anything,
          so it never makes a row public. The token's status is returned, so
          a rate limit or an outage stays a retry signal for the heal.
        - Without any token (a tokenless deployment): the anonymous view is
          the only view. It proves "public" when it is an HTTP 200 whose body
          says ``"private": false`` and names a valid numeric GitHub id.

        Cloning keeps its own anonymous retry for public repositories; this
        only decides what the metadata may authorize.
        """
        # Only trust cached entries whose visibility was verified against the
        # GitHub API; stale pre-migration entries may carry an unverified
        # "private": False and must not restore public access.
        cached = await self.cache.get_metadata(owner, repo) if use_cache else None
        if (
            isinstance(cached, dict)
            and cached.get("visibility_verified")
            and isinstance(cached.get("private"), bool)
        ):
            return cached, 200

        headers = {"Accept": "application/vnd.github.v3+json"}
        from app.github_issues import resolve_github_token
        auth_token = token or resolve_github_token(f"{owner}/{repo}")
        if auth_token:
            headers["Authorization"] = f"token {auth_token}"

        metadata: Dict[str, Any] = {
            "owner": owner,
            "name": repo,
            "private": True,
            "visibility_verified": False,
            "description": "",
            "language": None,
            "stars": 0,
        }

        authenticated = "Authorization" in headers
        data, status = await self._get_repo_json(owner, repo, headers)
        private: Optional[bool] = None
        if data is not None:
            if authenticated:
                # An identity that may see private repos must say which it is:
                # only a real bool counts (null, missing, "false" do not).
                if isinstance(data, dict) and isinstance(data.get("private"), bool):
                    private = data["private"]
                if private is True and not _is_github_id(data.get("id")):
                    # A private answer without a valid numeric id cannot tie
                    # the row (or any grant) to one repository: it is not a
                    # verified answer. The row stays private and unverified
                    # with a transient (non-definite) HTTP 200 failure, so
                    # the heal retries it on its next pass without the
                    # definite-failure backoff (#132 review).
                    log.warning(
                        f"GitHub metadata for {owner}/{repo} says private but names no "
                        "valid repository id; visibility stays unverified"
                    )
                    private = None
            elif self._anonymous_confirms_public(owner, repo, data) and _is_github_id(
                data.get("id")
            ):
                # Tokenless deployment: the anonymous view is the only one,
                # and it must still name a valid id (#132 review).
                private = False
            if private is None:
                data = None

        if authenticated and private is False:
            # The token's view alone never makes a row public: an anonymous
            # lookup must also see a public repository with the same GitHub
            # id (#132 review). When it does not, the result is private and
            # unverified with the anonymous lookup's status. A rate limit
            # (403/429), a 5xx or a failed request is not a definite failure:
            # the startup heal checks the row again later and stops its pass
            # on that status instead of spending more quota; /repo index
            # re-checks it on demand.
            anon_headers = {k: v for k, v in headers.items() if k != "Authorization"}
            anon_data, anon_status = await self._get_repo_json(owner, repo, anon_headers)
            authed_id = data.get("id") if _is_github_id(data.get("id")) else None
            anon_id = (
                anon_data.get("id")
                if isinstance(anon_data, dict) and _is_github_id(anon_data.get("id"))
                else None
            )
            # Both lookups must name a valid numeric id, and the same one: a
            # missing or invalid id on either side never confirms (#132
            # review).
            confirmed = (
                anon_data is not None
                and self._anonymous_confirms_public(owner, repo, anon_data)
                and authed_id is not None
                and anon_id == authed_id
            )
            if not confirmed:
                if anon_data is not None and (authed_id is None or anon_id != authed_id):
                    log.warning(
                        f"GitHub metadata for {owner}/{repo} does not name one valid "
                        f"repository id (token: {authed_id}, anonymous: {anon_id}); "
                        "treating it as private"
                    )
                data, private, status = None, None, anon_status

        # No anonymous fallback when the token's own lookup failed: an
        # anonymous answer alone cannot be matched against the token's id, so
        # it never authorizes "public", and its status (say a 404 after the
        # token's 429) must not replace the token's retry signal (#132
        # review).
        if data is None:
            log.warning(
                f"GitHub metadata fetch for {owner}/{repo} ended with HTTP {status}; "
                "treating repository as private (visibility unverified)"
            )
            if not use_cache:
                await self.cache.set_metadata(owner, repo, {"visibility_verified": False})
            return metadata, status

        stars = data.get("stargazers_count", 0)
        if isinstance(stars, float) and not math.isfinite(stars):
            # 1e999 decodes as inf, which json.dumps writes as bare Infinity:
            # json_valid() then rejects the row and its grants. Null, as the
            # metadata reader reads it (#132 review).
            stars = None
        metadata.update({
            "private": private,
            "visibility_verified": True,
            "description": data.get("description") or "",
            "language": data.get("language"),
            "stars": stars,
        })
        # GitHub's numeric repo id: survives renames, and tells a renamed or
        # replaced repo apart from the one that was indexed (#128).
        if _is_github_id(data.get("id")):
            metadata["id"] = data["id"]
        # The cache is shared by owner/repo across guilds and users; only a
        # public repository's metadata goes in it (#128).
        if private is False:
            await self.cache.set_metadata(owner, repo, metadata)
        elif not use_cache:
            # A fresh lookup that did not confirm "public" replaces any cached
            # public entry with one the cache check above never trusts.
            await self.cache.set_metadata(owner, repo, {"visibility_verified": False})
        return metadata, status

    async def _create_repo_index(
        self,
        guild_id: Optional[str],
        repo_url: str,
        owner: str,
        repo: str,
        commit_sha: str,
        is_private: bool,
        indexing_mode: str,
        metadata: Dict[str, Any]
    ) -> int:
        """Create new repo_index entry.

        Returns:
            Repository ID
        """
        async with self._write_tx():
            repo_id = await self._create_repo_index_unlocked(
                guild_id, repo_url, owner, repo, commit_sha, is_private, indexing_mode, metadata
            )
            await self.db.commit()
        return repo_id

    async def _create_repo_index_unlocked(
        self, guild_id, repo_url, owner, repo, commit_sha, is_private, indexing_mode, metadata
    ) -> int:
        """Insert the repo_index row (caller holds the write lock; no commit)."""
        access_level = "private_filtered" if is_private else "public"
        cursor = await self.db.execute(
            """
            INSERT INTO repo_index (
                guild_id, repo_url, repo_owner, repo_name, commit_sha,
                indexed_at, is_private, access_level, indexing_mode, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                guild_id, repo_url, owner, repo, commit_sha,
                now_iso(), int(is_private), access_level, indexing_mode,
                json.dumps(stamp_visibility_version(metadata))
            )
        )
        return cursor.lastrowid

    async def _update_repo_index(
        self,
        repo_id: int,
        commit_sha: str,
        indexing_mode: str,
        metadata: Dict[str, Any],
        is_private: bool,
        access_level: str,
    ) -> None:
        """Update existing repo_index entry, including re-validated visibility."""
        async with self._write_tx():
            await self._update_repo_index_unlocked(
                repo_id, commit_sha, indexing_mode, metadata,
                is_private=is_private, access_level=access_level,
            )
            await self.db.commit()

    async def _update_repo_index_unlocked(
        self, repo_id, commit_sha, indexing_mode, metadata, *, is_private, access_level
    ) -> None:
        """As _update_repo_index, inside the caller's write group (no commit)."""
        await self.db.execute(
            """
            UPDATE repo_index
            SET commit_sha = ?, indexing_mode = ?, metadata_json = ?,
                is_private = ?, access_level = ?, last_updated = ?
            WHERE id = ?
            """,
            (
                commit_sha, indexing_mode, json.dumps(stamp_visibility_version(metadata)),
                int(is_private), access_level, now_iso(), repo_id,
            )
        )

    async def _index_files_and_symbols(
        self, repo_id: int, clone_path: Path, indexing_mode: str
    ) -> Tuple[int, int]:
        """Index files and extract symbols, as one transaction under the
        write lock (see __init__), so no other commit lands in the middle."""
        async with self._write_tx():
            counts = await self._index_files_and_symbols_unlocked(
                repo_id, clone_path, indexing_mode
            )
            await self.db.commit()
            return counts

    async def _index_files_and_symbols_unlocked(
        self,
        repo_id: int,
        clone_path: Path,
        indexing_mode: str,
        prepared: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[int, int]:
        """Write files and symbols (caller holds the write lock).

        ``prepared`` is what _collect_files_and_symbols returned; when it is
        not given, the checkout is read here, in a worker thread.

        Returns:
            (file_count, symbol_count) tuple
        """
        if prepared is None:
            prepared = await asyncio.to_thread(
                self._collect_files_and_symbols, clone_path, indexing_mode
            )
        file_count = 0
        symbol_count = 0
        indexed_at = now_iso()
        for entry in prepared:
            cursor = await self.db.execute(
                """
                INSERT OR REPLACE INTO repo_files (
                    repo_id, file_path, file_type, language, content_hash, line_count, indexed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    repo_id, entry["path"], entry["file_type"], entry["language"],
                    entry["content_hash"], entry["line_count"], indexed_at,
                ),
            )
            file_id = cursor.lastrowid
            file_count += 1
            symbols = _flatten_symbols(entry["symbols"])
            if symbols:
                await self.db.executemany(
                    """
                    INSERT INTO repo_symbols (
                        file_id, symbol_type, symbol_name, qualified_name,
                        line_start, line_end, signature, docstring
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            file_id, symbol["type"], symbol["name"],
                            symbol.get("qualified_name"), symbol["line_start"],
                            symbol["line_end"], symbol.get("signature"),
                            symbol.get("docstring"),
                        )
                        for symbol in symbols
                    ],
                )
                symbol_count += len(symbols)
        return file_count, symbol_count

    def _collect_files_and_symbols(
        self, clone_path: Path, indexing_mode: str
    ) -> List[Dict[str, Any]]:
        """Read a checkout's indexable files and extract their symbols.

        Blocking (filesystem and parsing) and free of database access: run it
        in a worker thread, before the write transaction opens.

        Raises RuntimeError when an indexable file cannot be read: the
        rebuild then stops before its transaction, so the previous index
        stays instead of being replaced by one that silently lacks those
        files (#132 deep review).
        """
        from app.repo_parsers import extract_symbols

        repo_config = self._load_repo_config(clone_path)
        clone_root = clone_path.resolve()
        entries: List[Dict[str, Any]] = []
        unreadable: List[str] = []

        for file_path in clone_path.rglob("*"):
            if not file_path.is_file():
                continue

            # Calculate relative path for filtering
            try:
                relative = file_path.relative_to(clone_path)
            except ValueError:
                continue
            relative_path = str(relative)

            # Skip hidden files and directories (repository-relative only)
            if any(part.startswith(".") for part in relative.parts):
                continue

            # Reject symlinks whose targets escape the repository
            try:
                resolved = file_path.resolve(strict=True)
            except OSError:
                continue
            if not resolved.is_relative_to(clone_root):
                log.warning(f"Skipping {relative_path}: target escapes repository root")
                continue
            # A symlink is an alias of the file it resolves to: the hidden,
            # ignore and redaction rules apply to that file's path as well, so
            # an alias cannot index content the configuration hides (#132
            # review).
            target = resolved.relative_to(clone_root)
            target_path = str(target)
            if target_path != relative_path and any(
                part.startswith(".") for part in target.parts
            ):
                continue

            # Check against repository config
            if repo_config.should_ignore(relative_path) or repo_config.should_ignore(target_path):
                continue

            # Determine file type and language
            file_type, language = self._classify_file(file_path)
            if file_type == "other":
                continue

            # Read file content
            try:
                content = file_path.read_text(encoding="utf-8", errors="ignore")
            except Exception as e:
                log.warning(f"Failed to read {file_path}: {e}")
                unreadable.append(relative_path)
                continue

            # Check redaction
            if repo_config.should_redact(relative_path) or repo_config.should_redact(target_path):
                content = "# REDACTED BY REPO CONFIGURATION\n"
                content_hash = "redacted"
            else:
                content_hash = hashlib.sha256(content.encode()).hexdigest()

            symbols: List[Dict[str, Any]] = []
            if indexing_mode == "full" and file_type == "code" and content_hash != "redacted":
                symbols = extract_symbols(content, language, relative_path)

            entries.append({
                "path": relative_path,
                "file_type": file_type,
                "language": language,
                "content_hash": content_hash,
                "line_count": content.count("\n") + 1,
                "symbols": symbols,
            })
        if unreadable:
            shown = ", ".join(sorted(unreadable)[:5])
            more = f" and {len(unreadable) - 5} more" if len(unreadable) > 5 else ""
            raise RepoIndexError(
                f"{len(unreadable)} file(s) in the checkout could not be read "
                f"({shown}{more}). The previous index was kept; try again, or "
                "re-index with rebuild:True for a fresh checkout."
            )
        return entries

    def _load_repo_config(self, clone_path: Path):
        """Load repository configuration, honoring each file's format.

        `.chatmaster.yaml`/`.chatmaster.yml` are parsed as YAML via
        RepoConfigParser; `.aiignore` is parsed as its documented
        line-based ignore-pattern format.
        """
        from app.repo_config_parser import RepoConfig, RepoConfigParser

        for name in (".chatmaster.yaml", ".chatmaster.yml"):
            # A symlinked config counts as present; the parser refuses it and
            # fails closed instead of reading through the link.
            if (clone_path / name).is_symlink() or (clone_path / name).is_file():
                return RepoConfigParser.load(clone_path)

        aiignore = clone_path / ".aiignore"
        if aiignore.is_symlink():
            # The link could point at a host file outside the checkout.
            log.warning("Refusing symlinked .aiignore; failing closed (all files ignored)")
            return RepoConfig(ignore_patterns=["*"], strict_mode=True)
        if aiignore.is_file():
            # Same bound as .chatmaster.yaml: every pattern is matched against
            # every file, so an oversized list from a third-party repository
            # is refused. An unreadable or oversized file fails closed.
            limit = RepoConfigParser.MAX_CONFIG_BYTES
            try:
                with open(aiignore, "rb") as f:
                    raw = f.read(limit + 1)
            except OSError as e:
                log.warning(
                    "Failed to read .aiignore (%s); failing closed (all files ignored)",
                    type(e).__name__,
                )
                return RepoConfig(ignore_patterns=["*"], strict_mode=True)
            if len(raw) > limit:
                log.warning(
                    ".aiignore exceeds the %d-byte limit; failing closed (all files ignored)",
                    limit,
                )
                return RepoConfig(ignore_patterns=["*"], strict_mode=True)
            patterns: List[str] = []
            for raw_line in raw.decode("utf-8", errors="ignore").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                patterns.append(line)
            return RepoConfig(ignore_patterns=patterns)

        return RepoConfig()

    async def _index_documentation(
        self, repo_id: int, clone_path: Path, owner: str, repo: str
    ) -> None:
        """Index documentation under the write lock (see __init__)."""
        async with self._write_tx():
            await self._index_documentation_unlocked(repo_id, clone_path, owner, repo)
            await self.db.commit()

    @asynccontextmanager
    async def _write_tx(self) -> AsyncIterator[None]:
        """One write group on the shared connection: holds the write lock,
        and on any error or cancellation rolls back before releasing it, so
        no half-done transaction stays open (holding SQLite's write lock)
        or gets committed by the next writer. Every write uses this.

        The group starts with BEGIN IMMEDIATE, so SQLite's write lock is held
        from the first read: a state check inside the group and the writes
        that depend on it cannot be split by a writer on another connection
        (the tools demote rows on their own connection). Whatever is still
        open on a normal exit is committed."""
        async with self._write_lock:
            try:
                if not self.db.in_transaction:
                    await self.db.execute("BEGIN IMMEDIATE")
                yield
                if self.db.in_transaction:
                    await self.db.commit()
            except BaseException:
                await self._rollback_quietly()
                raise

    async def _rollback_quietly(self) -> None:
        """Drop a failed write group's uncommitted rows, so the next commit
        on the shared connection does not persist them."""
        try:
            await self.db.rollback()
        except Exception:
            log.warning("Rollback after a failed repository write failed", exc_info=True)

    async def _index_documentation_unlocked(
        self,
        repo_id: int,
        clone_path: Path,
        owner: str,
        repo: str,
        prepared: Any = _NOT_PREPARED,
    ) -> None:
        """Write documentation (README) rows (caller holds the write lock).

        ``prepared`` is what _collect_readme returned (None when the checkout
        has no README); when it is not given, the checkout is read here, in a
        worker thread.
        """
        if prepared is _NOT_PREPARED:
            prepared = await asyncio.to_thread(self._collect_readme, clone_path, owner, repo)
        if prepared is None:
            return
        file_name, title, content = prepared
        await self.db.execute(
            """
            INSERT INTO repo_docs (repo_id, doc_type, file_path, title, content, indexed_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (repo_id, "readme", file_name, title, content, now_iso()),
        )

    def _collect_readme(
        self, clone_path: Path, owner: str, repo: str
    ) -> Optional[Tuple[str, str, str]]:
        """The checkout's README as (file name, title, content), or None.
        Blocking and free of database access (see _collect_files_and_symbols)."""
        clone_root = clone_path.resolve()
        for pattern in ("README.md", "README.rst", "README.txt", "README"):
            readme_path = clone_path / pattern
            if readme_path.is_symlink():
                # After _reset_worktree a regular file here is the committed
                # blob; a committed symlink would read whatever it points at
                # in the checkout (e.g. .git/config), not committed content
                # (#128 review).
                log.warning(f"Skipping {pattern}: it is a symbolic link")
                continue
            if not readme_path.is_file():
                continue
            try:
                resolved = readme_path.resolve(strict=True)
            except OSError:
                continue
            if not resolved.is_relative_to(clone_root):
                log.warning(f"Skipping {pattern}: target escapes repository root")
                continue
            # A README that exists but cannot be read raises (OSError): the
            # rebuild stops before it purges the docs. None means no README.
            content = readme_path.read_text(encoding="utf-8", errors="ignore")
            return pattern, f"{owner}/{repo} README", content
        return None

    def _classify_file(self, file_path: Path) -> Tuple[str, Optional[str]]:
        """Classify file by type and language.

        Args:
            file_path: Path to file

        Returns:
            (file_type, language) tuple
        """
        suffix = file_path.suffix.lower()

        # Code files
        language_map = {
            ".py": "python",
            ".js": "javascript",
            ".mjs": "javascript",
            ".cjs": "javascript",
            ".ts": "typescript",
            ".mts": "typescript",
            ".cts": "typescript",
            ".jsx": "javascript",
            ".tsx": "typescript",
            ".cs": "csharp",
            ".java": "java",
            ".go": "go",
            ".rs": "rust",
            ".cpp": "cpp",
            ".cc": "cpp",
            ".cxx": "cpp",
            ".c": "c",
            ".h": "c",
            ".hpp": "cpp",
            ".hh": "cpp",
            ".hxx": "cpp",
            ".h++": "cpp",
            ".inl": "cpp",
            ".asm": "assembly",
            ".s": "assembly",
            ".inc": "assembly",
            ".nasm": "assembly",
            ".masm": "assembly",
        }
        if suffix in language_map:
            return "code", language_map[suffix]

        # Documentation files
        doc_extensions = {".md", ".rst", ".txt", ".adoc"}
        if suffix in doc_extensions:
            return "docs", None

        # Config files
        config_extensions = {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg"}
        if suffix in config_extensions or file_path.name in {"Dockerfile", "Makefile"}:
            return "config", None

        # Test files (by name pattern)
        if "test" in file_path.name.lower() or "spec" in file_path.name.lower():
            return "test", None

        return "other", None

    def _row_to_repo_info(self, row) -> RepositoryInfo:
        """Convert database row to RepositoryInfo."""
        return RepositoryInfo(
            id=row[0],
            guild_id=row[1],
            repo_url=row[2],
            repo_owner=row[3],
            repo_name=row[4],
            commit_sha=row[5],
            indexed_at=row[6],
            last_updated=row[7],
            is_private=bool(row[8]),
            access_level=row[9],
            indexing_mode=row[11],
            file_count=row[12],
            symbol_count=row[13],
            metadata=_parse_metadata_json(row[14]),
        )

    def _row_to_file_info(self, row) -> FileInfo:
        """Convert database row to FileInfo."""
        return FileInfo(
            id=row[0],
            repo_id=row[1],
            file_path=row[2],
            file_type=row[3],
            language=row[4],
            content_hash=row[5],
            line_count=row[6],
            indexed_at=row[7]
        )

    def _row_to_symbol_info(self, row) -> SymbolInfo:
        """Convert database row to SymbolInfo."""
        return SymbolInfo(
            id=row[0],
            file_id=row[1],
            symbol_type=row[2],
            symbol_name=row[3],
            qualified_name=row[4],
            line_start=row[5],
            line_end=row[6],
            signature=row[7],
            docstring=row[8],
            parent_symbol_id=row[9]
        )

    # ========================================================================
    # Security Filtering Methods
    # ========================================================================

    async def check_access(
        self,
        repo_info: RepositoryInfo,
        user_id: str,
        query_text: str,
        query_type: str,
        guild_id: Optional[str] = None,
        requester: Optional[Any] = None,
    ) -> Tuple[bool, Optional[str], str]:
        """Check if user has access to repository and query is allowed.

        Authorization is bound to requester, guild, and repository:
        guild-owned repositories are only reachable from their own guild,
        and non-public repositories require an explicit, unexpired ACL
        entry — absent or expired entries are denied.

        Args:
            repo_info: Repository information
            user_id: Discord user ID
            query_text: The query or request
            query_type: Type of query ('search', 'file_fetch', 'symbol_lookup')
            guild_id: Guild the request originates from (None for DMs)
            requester: Optional app.repo_access.RepoRequester with the
                requester's live roles and channel, so role and channel
                grants can match; without it only a user grant does

        Returns:
            Tuple of (allowed, block_reason, user_access_level)
        """
        # Guild-owned repositories are only reachable from their own guild
        if repo_info.guild_id is not None and (
            guild_id is None or str(guild_id) != str(repo_info.guild_id)
        ):
            return False, "Repository is not available in this server", 'none'

        # Public repositories: always allowed
        if repo_info.access_level == 'public' and not repo_info.is_private:
            return True, None, 'full'

        # A grant is tied to one GitHub repository: a restricted row without a
        # confirmed numeric id, or whose identity cleanup is still pending,
        # cannot say which repository a grant was for, so no grant reads it
        # (same rule as the tools' readers, #132 review).
        row_meta = repo_info.metadata or {}
        if not _is_github_id(row_meta.get("id")) or row_meta.get(IDENTITY_CLEANUP_PENDING_KEY):
            return False, (
                "Access to this repository cannot be checked until its GitHub identity "
                f"is confirmed; a moderator can re-check it with "
                f"`/repo index {repo_info.repo_owner}/{repo_info.repo_name}`"
            ), 'none'

        # Non-public repositories require an explicit, unexpired ACL entry.
        # Read on this instance's connection (see _user_github_token).
        # The entries of every principal the requester matches: the user, and
        # (given live Discord facts) their roles and the channel (ops #140).
        from app.repo_access import RepoRequester, best_grant

        # Facts about another user are ignored, as in the tools' readers.
        who = requester
        if who is None or str(who.user_id) != str(user_id):
            who = RepoRequester(user_id=str(user_id))
        keys = who.principal_keys(repo_info.guild_id)
        rows = []
        if keys:
            marks = ",".join("?" for _ in keys)
            async with self.db.execute(
                "SELECT access_level, expires_at FROM repo_access_control "
                f"WHERE repo_id = ? AND user_id IN ({marks})",
                (repo_info.id, *keys),
            ) as cur:
                rows = await cur.fetchall()
        user_access, why = best_grant(
            {"access_level": r[0], "expires_at": r[1]} for r in rows
        )

        # Issue #128: do not call a repo private when its visibility was
        # simply never confirmed.
        verified = bool((repo_info.metadata or {}).get("visibility_verified"))
        subject = "this private repository" if verified else "this repository"
        unverified_hint = "" if verified else (
            f" (its GitHub visibility could not be confirmed; a moderator can re-check it "
            f"with `/repo index {repo_info.repo_owner}/{repo_info.repo_name}`)"
        )

        if user_access is None:
            if why == "expired":
                return False, f"Access to {subject} has expired", 'none'
            if why == "revoked":
                return False, f"Access to {subject} has been revoked", 'none'
            return False, f"No access granted for {subject}{unverified_hint}", 'none'

        # Check if query should be blocked
        should_block, block_reason = self.security_filter.should_block_query(
            query_text,
            repo_info.access_level
        )

        if should_block:
            return False, block_reason, user_access

        return True, None, user_access

    async def filter_search_results(
        self,
        results: str,
        repo_info: RepositoryInfo,
        user_access: str
    ) -> str:
        """Filter search results based on security level.

        Args:
            results: Search results text
            repo_info: Repository information
            user_access: User's access level

        Returns:
            Filtered results
        """
        if self.security_filter.should_filter_content(repo_info.access_level, user_access):
            return self.security_filter.filter_content(results, repo_info.access_level)
        return results

    async def filter_file_content(
        self,
        content: str,
        repo_info: RepositoryInfo,
        user_access: str,
        file_path: str
    ) -> str:
        """Filter file content based on security level.

        Args:
            content: File content
            repo_info: Repository information
            user_access: User's access level
            file_path: Path to the file (used to determine language)

        Returns:
            Filtered content
        """
        if not self.security_filter.should_filter_content(repo_info.access_level, user_access):
            return content

        # Determine language from file extension
        language = None
        if file_path:
            ext = Path(file_path).suffix.lower()
            language_map = {
                '.py': 'python',
                '.js': 'javascript',
                '.ts': 'typescript',
                '.cs': 'csharp',
                '.java': 'java',
                '.go': 'go',
                '.rs': 'rust',
            }
            language = language_map.get(ext)

        return self.security_filter.sanitize_code_snippet(
            content,
            repo_info.access_level,
            language
        )

    async def log_access(
        self,
        repo_info: RepositoryInfo,
        user_id: str,
        guild_id: Optional[str],
        query_text: str,
        query_type: str,
        blocked: bool,
        block_reason: Optional[str],
        results_count: int
    ):
        """Log repository access to audit log.

        Args:
            repo_info: Repository information
            user_id: Discord user ID
            guild_id: Discord guild ID
            query_text: The query or request
            query_type: Type of query
            blocked: Whether the query was blocked
            block_reason: Reason for blocking
            results_count: Number of results returned
        """
        # Written on this instance's connection (see _user_github_token),
        # under the write lock; same row as Storage.log_repo_access writes.
        from app.storage import REPO_AUDIT_INSERT_SQL

        # The repository this row is for, not only the index id (#72).
        gh_id = (repo_info.metadata or {}).get("id")
        if not (isinstance(gh_id, int) and not isinstance(gh_id, bool) and gh_id > 0):
            gh_id = None
        async with self._write_tx():
            await self.db.execute(
                REPO_AUDIT_INSERT_SQL,
                (
                    repo_info.id, user_id, guild_id, query_text, query_type,
                    int(blocked), block_reason, results_count, now_iso(),
                    repo_info.repo_url or None, repo_info.id, gh_id, repo_info.id,
                ),
            )
            await self.db.commit()
