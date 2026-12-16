"""Repository code search functionality.

Provides semantic code search across GitHub repositories using:
1. GitHub Code Search API (primary, requires authentication)
2. Local ripgrep search (fallback, requires repository clone)
"""

import asyncio
import base64
import json
import logging
import re
from urllib.parse import quote
import os
import shutil
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Deque, Dict, List, Optional, Tuple, Union
import aiohttp

from app.repo_cache import RepoCacheManager, search_cache_prefix
from app.repo_knowledge import SEARCH_CLONE_DIR, validate_repo_components

log = logging.getLogger(__name__)

# Hashed into every search cache key (see _get_search_cache_key).
_SEARCH_CACHE_KEY_VERSION = "search-identity-v2"


@dataclass
class SearchResult:
    """Represents a single code search result."""
    file_path: str
    line_number: int
    line_content: str
    context_before: List[str]
    context_after: List[str]
    match_score: float = 1.0


@dataclass
class SearchResponse:
    """Complete search response with results and metadata."""
    query: str
    repo_owner: str
    repo_name: str
    results: List[SearchResult]
    total_count: int
    search_method: str  # "github_api" or "local_ripgrep"
    truncated: bool = False
    # The max_results cap itself dropped a result (a snippet, or for the
    # unfiltered API a file past a page sized by the cap), as opposed to a
    # page cut short by pagination or an incomplete search (#132 review).
    capped: bool = False
    # Caveats the caller must show with the results (e.g. the built-in
    # search could not run the query as a regex) (#132 review).
    notes: List[str] = field(default_factory=list)


# A search clone older than this is re-cloned before it is searched, so
# searches follow upstream commits (public rows are always searched locally).
SEARCH_CLONE_MAX_AGE_SECONDS = 6 * 3600
# The GitHub id a search checkout was admitted for (see
# _ensure_repo_cloned_locked), kept inside the checkout's .git folder: it
# moves with the checkout when staging is published, is removed with it, and
# is never searched (both backends skip .git) (#132 review).
SEARCH_CLONE_ID_MARKER = "chatmaster-admitted-repo-id"


def search_clone_path(cache_dir: Union[str, Path], owner: str, repo: str) -> Path:
    """Where the anonymous search clone of owner/repo lives. GitHub names are
    case-insensitive, so the path is case-folded: every spelling of a name
    uses one checkout, and cleanup of any spelling removes it (#132 review).
    No validation here; callers check the components first."""
    return Path(cache_dir) / SEARCH_CLONE_DIR / owner.lower() / repo.lower()
# Files larger than this are skipped by the built-in (no ripgrep) search.
_PY_SEARCH_MAX_FILE_BYTES = 1_000_000
# Longest ripgrep JSON line read (longer ones are skipped), and how much of
# ripgrep's stderr is kept for the error log.
_RG_MAX_LINE_BYTES = 1_000_000
_RG_STDERR_KEEP = 4096
# How long a stopped search waits for the rest of ripgrep's stdout (read
# and discarded) to reach its end.
_RG_DRAIN_SECONDS = 5
_RG_SKIPPED_NOTE = (
    "Some ripgrep output was too long to read and was skipped; matches on very "
    "long lines may be missing."
)
RG_SKIPPED_NOTE = _RG_SKIPPED_NOTE
# A query ripgrep cannot read as a regular expression (an unclosed
# parenthesis, as in "def check_access(") is searched again as plain text.
RG_LITERAL_RETRY_NOTE = (
    "This query is not a valid regular expression, so it was matched as plain text."
)


class _RegexParseError(Exception):
    """ripgrep refused the query as a regular expression."""

# ripgrep reports a path or line that is not valid UTF-8 as base64 bytes; it
# is shown decoded, with the undecodable bytes replaced (#132 review).
RG_UNDECODABLE_NOTE = (
    "Some file names or lines are not valid UTF-8; bytes that could not be "
    "displayed are shown as �."
)
# Notes that make a search's total_count a lower bound, not an exact count:
# the API stopped early or only its first page was filtered, ripgrep
# output was skipped, or the built-in search skipped a large file. The
# formatter in app/tools.py looks for them (they are cached with the
# response, #132 review).
API_INCOMPLETE_NOTE = (
    "GitHub's code search did not complete (incomplete_results); more matches "
    "may exist than were returned."
)
# GitHub's code search covers only the default branch and skips files above
# its size limit, and says nothing when a match is in one of those. Added
# to restricted (ID-bound) searches, which have no local fallback; not a
# lower-bound note: the count is exact for what GitHub searches
# (#132 review).
API_COVERAGE_NOTE = (
    "GitHub's code search covers only the default branch and skips files above "
    "its size limit; matches elsewhere are not found."
)
API_FIRST_PAGE_NOTE = (
    "The file filter was applied to the first page of GitHub's results; more "
    "matching files may exist."
)
# The built-in search (no ripgrep) skips files over _PY_SEARCH_MAX_FILE_BYTES.
BUILTIN_SKIPPED_NOTE = (
    "Some files were larger than the built-in search reads (1 MB) and were "
    "skipped; matches in them are missing."
)
# The built-in search could not read a file the pattern selects (e.g. a
# permission error): its matches are missing, and the answer is not cached,
# so a later search reads the file again once it is readable (#132 review).
BUILTIN_UNREADABLE_NOTE = (
    "Some files could not be read by the built-in search and were skipped; "
    "matches in them are missing."
)
LOWER_BOUND_NOTES = (
    API_INCOMPLETE_NOTE, API_FIRST_PAGE_NOTE, RG_SKIPPED_NOTE, BUILTIN_SKIPPED_NOTE,
    BUILTIN_UNREADABLE_NOTE,
)

# In-flight search-clone preparations by "owner/repo" (lowercase). A clone
# runs as its own task, so a tool call that times out (30 s) does not kill a
# slower first clone; the next search reuses the finished checkout.
_CLONE_TASKS: Dict[str, "asyncio.Task[Optional[Path]]"] = {}


# A glob token: "*", "?", a literal character, or a character class as
# (negated, ((low, high), ...)).
_GlobToken = Union[str, Tuple[bool, Tuple[Tuple[str, str], ...]]]


def _glob_tokens(pattern: str) -> List[_GlobToken]:
    """Split one glob segment into tokens. A character class is ``[abc]``,
    ``[a-z]`` or a negated ``[!abc]`` / ``[^abc]``, and a ']' right after
    the opening bracket is a member; a '[' with no closing ']' is a literal
    character here, but validate_file_pattern refuses it, as ripgrep does
    (#132 review)."""
    tokens: List[_GlobToken] = []
    i, n = 0, len(pattern)
    while i < n:
        if pattern[i] == "[":
            j = i + 1
            negated = j < n and pattern[j] in "!^"
            if negated:
                j += 1
            start = j
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j < n:
                body = pattern[start:j]
                ranges: List[Tuple[str, str]] = []
                k = 0
                while k < len(body):
                    if k + 2 < len(body) and body[k + 1] == "-":
                        ranges.append((body[k], body[k + 2]))
                        k += 3
                    else:
                        ranges.append((body[k], body[k]))
                        k += 1
                tokens.append((negated, tuple(ranges)))
                i = j + 1
                continue
        tokens.append(pattern[i])
        i += 1
    return tokens


def _has_unclosed_class(pattern: str) -> bool:
    """True when a '[' in one glob segment opens a character class that never
    closes (``[ab.py``, ``[!].py``). The scan follows ``_glob_tokens``: a ']'
    right after the opening bracket (or after its '!' / '^') is a member."""
    i, n = 0, len(pattern)
    while i < n:
        if pattern[i] == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                return True
            i = j + 1
            continue
        i += 1
    return False


def _has_chained_range(pattern: str) -> bool:
    """True when a character class in one glob segment chains ranges, such
    as ``[a-c-e]``: ripgrep extends the range to ``a-e`` while the built-in
    and API filters read ``a-c``, ``-`` and ``e``. A '-' that ends the class
    (``[a-c-]``) is a literal member in every backend. The scan follows
    ``_glob_tokens`` (#132 review)."""
    i, n = 0, len(pattern)
    while i < n:
        if pattern[i] == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            start = j
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                return False
            body = pattern[start:j]
            k = 0
            while k < len(body):
                if k + 2 < len(body) and body[k + 1] == "-":
                    k += 3
                    if k + 1 < len(body) and body[k] == "-":
                        return True
                else:
                    k += 1
            i = j + 1
            continue
        i += 1
    return False


def _ascii_fold(ch: str) -> str:
    """``ch`` with an ASCII capital lowered (any other character as is)."""
    return ch.lower() if "A" <= ch <= "Z" else ch


def _ascii_swap(ch: str) -> str:
    """``ch``'s ASCII case equivalent (itself when it is not an ASCII letter)."""
    if "A" <= ch <= "Z":
        return ch.lower()
    if "a" <= ch <= "z":
        return ch.upper()
    return ch


def _token_matches(token: _GlobToken, ch: str) -> bool:
    """Case-insensitive (ASCII only, as ripgrep's --glob-case-insensitive).
    A class tests the byte and its ASCII case equivalent against the
    original range endpoints before negation, as ripgrep does: '[A-z]'
    keeps '_' and '`' (between 'Z' and 'a'), '[a-z]' matches 'B', and
    '[!a-z]' rejects 'B' (#132 review)."""
    if isinstance(token, tuple):
        negated, ranges = token
        alt = _ascii_swap(ch)
        member = any(lo <= ch <= hi or lo <= alt <= hi for lo, hi in ranges)
        return member != negated
    return token == "?" or _ascii_fold(token) == _ascii_fold(ch)


def _segment_matches(name: str, pattern: str) -> bool:
    """One path segment against '*' / '?' wildcards and '[...]' character
    classes (no regex: a dynamic program, O(len(name) * len(pattern)) token
    tests, whatever the input)."""
    tokens = _glob_tokens(pattern)
    n = len(name)
    prev = [True] + [False] * n
    for tok in tokens:
        star = tok == "*"
        cur = [prev[0] and star] + [False] * n
        for i in range(1, n + 1):
            if star:
                cur[i] = prev[i] or cur[i - 1]
            else:
                cur[i] = prev[i - 1] and _token_matches(tok, name[i - 1])
        prev = cur
    return prev[n]


def _path_matches(parts: List[str], pats: List[str]) -> bool:
    """Path segments against glob segments, where a '**' segment matches zero
    or more directories (again a bounded dynamic program)."""
    n, m = len(parts), len(pats)
    prev = [True] + [False] * n
    for j in range(1, m + 1):
        pat = pats[j - 1]
        cur = [prev[0] and pat == "**"] + [False] * n
        for i in range(1, n + 1):
            if pat == "**":
                cur[i] = prev[i] or cur[i - 1]
            else:
                cur[i] = prev[i - 1] and _segment_matches(parts[i - 1], pat)
        prev = cur
    return prev[n]


def _ends_with_literal_hyphen(body: str) -> bool:
    """Whether a class body's last member is a standalone '-' (not the end
    of a range), parsed as _glob_tokens does."""
    k, last_single = 0, False
    while k < len(body):
        if k + 2 < len(body) and body[k + 1] == "-":
            k += 3
            last_single = False
        else:
            last_single = body[k] == "-"
            k += 1
    return last_single


def _ripgrep_glob(pattern: str) -> str:
    """``pattern`` (already validated) as given to ripgrep's --glob. ripgrep
    emits a negated class such as '[!x]' into its regex without a separator
    guard, so it would match '/' ('a[!x]b' selects 'a/b'), while the
    built-in and API filters match one path segment at a time. '/' is
    added to every negated class, so all backends select the same files
    (#132 review). A positive class that spans '/' is refused by
    validate_file_pattern; no class holds a literal '/' (the pattern is
    split at '/'). A pattern without '/' matches a basename at any depth;
    once the added '/' makes ripgrep treat it as a path glob, '**/' keeps
    that (#132 review)."""
    out: List[str] = []
    i, n = 0, len(pattern)
    while i < n:
        if pattern[i] == "[":
            j = i + 1
            negated = j < n and pattern[j] in "!^"
            if negated:
                j += 1
            start = j
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j < n:
                body = pattern[start:j]
                if negated:
                    # A standalone trailing '-' is a literal member: keep it
                    # last, so the added '/' does not form a range with it.
                    # A '-' that ends a range ('[!---]') is not: '/' goes
                    # after it (#132 review).
                    if _ends_with_literal_hyphen(body):
                        body = body[:-1] + "/-"
                    else:
                        body = body + "/"
                out.append(pattern[i:start] + body + "]")
                i = j + 1
                continue
        out.append(pattern[i])
        i += 1
    rewritten = "".join(out)
    if "/" not in pattern and "/" in rewritten:
        rewritten = "**/" + rewritten
    return rewritten


def _glob_units(text: str) -> str:
    """``text`` as its UTF-8 bytes, one character per byte. ripgrep's glob
    matcher works on bytes with ASCII-only case folding, so '?' and a
    negated class consume one byte, not one character: '?.py' matches
    'a.py' but not 'é.py' (two bytes). Matching these units gives every
    backend ripgrep's reading (#132 review). Case is not folded here: the
    pattern keeps its original range endpoints and _token_matches folds
    each comparison (#132 review)."""
    return text.encode("utf-8", errors="surrogatepass").decode("latin-1")


def _glob_matches(rel_path: str, pattern: str, local: bool = False) -> bool:
    """ripgrep-like glob test, case-insensitive: a pattern without '/'
    matches the file name at any depth; one with '/' matches the path from
    the checkout root, with '**' standing for zero or more directories.
    Both are compared as UTF-8 bytes (see _glob_units). ``local``: the path
    came from the local filesystem, so its original bytes are recovered
    with os.fsencode (a POSIX name that is not UTF-8 arrives
    surrogate-escaped, one surrogate per raw byte), as ripgrep sees them;
    API paths are real text and stay UTF-8 (#132 review)."""
    path_units = (
        os.fsencode(rel_path).decode("latin-1") if local else _glob_units(rel_path)
    )
    rel_path, pattern = path_units, _glob_units(pattern)
    if "/" not in pattern:
        return _segment_matches(rel_path.rsplit("/", 1)[-1], pattern)
    pats = pattern.strip("/").split("/")
    if len(pats) > 1 and pats[-1] == "**":
        # A trailing '/**' needs at least one path component below it, as in
        # ripgrep: 'src/**' matches 'src/a.py' but not a file named 'src'.
        # An inner '/**/' still matches zero directories (#132 review).
        pats.append("*")
    return _path_matches(rel_path.split("/"), pats)


# Without ripgrep, the query is matched as literal text (a case-insensitive
# substring of each line) and never run as a regular expression: Python's
# engine backtracks and holds the GIL, so a crafted pattern could stall the
# bot. When the query has regex syntax, the response says so
# (SearchResponse.notes) (#132 review).
try:  # Python 3.11+
    from re import _constants as _sre_constants, _parser as _sre_parser
except ImportError:  # pragma: no cover - older Pythons
    import sre_constants as _sre_constants  # type: ignore[no-redef]
    import sre_parse as _sre_parser  # type: ignore[no-redef]

BUILTIN_LITERAL_NOTE = (
    "ripgrep is not installed on the bot's host, so this query was matched as "
    "literal text, not as a regular expression. A regex search may find other matches."
)


def _is_plain_literal(query: str) -> bool:
    """True when a regex engine would read the query as exactly its own text:
    it parses to literal characters only, with no escapes. The pattern is
    only parsed, never run."""
    try:
        parsed = _sre_parser.parse(query)
    except Exception:  # re.error, or too deeply nested
        return False
    chars: List[str] = []
    for op, av in parsed:
        if op is not _sre_constants.LITERAL:
            return False
        chars.append(chr(av))
    return "".join(chars) == query


# A glob: path characters and glob syntax only. No whitespace, quotes,
# parentheses or ':' that would add terms or qualifiers (repo:, org:) to a
# GitHub search query (#128 review).
_FILE_PATTERN_RE = re.compile(r"[A-Za-z0-9_.*?/\[\]!+-]{1,200}")


class RepositoryIdentityError(RuntimeError):
    """A search result did not come from the expected GitHub repository id."""


def validate_file_pattern(file_pattern: str) -> None:
    """Raise ValueError unless ``file_pattern`` is a plain glob such as
    ``*``, ``*.py``, ``src/[ab].py`` or ``src/**/*.ts``.

    Only syntax every search backend reads the same way is accepted: brace
    alternation (``*.{py,ts}``) and a leading ``!`` (ripgrep's exclusion)
    are refused, since the built-in matcher would read them as literal
    characters (#132 review). ``[!...]`` inside a character class is fine."""
    if isinstance(file_pattern, str) and any(c in file_pattern for c in "{},"):
        raise ValueError(
            "Invalid file_pattern: brace alternation such as '*.{py,ts}' is not "
            "supported; search one glob at a time, such as '*.py'"
        )
    if isinstance(file_pattern, str) and file_pattern.startswith("!"):
        raise ValueError(
            "Invalid file_pattern: a leading '!' (exclusion) is not supported; "
            "give the files to search, such as '*.py'"
        )
    if not isinstance(file_pattern, str) or not _FILE_PATTERN_RE.fullmatch(file_pattern):
        raise ValueError(
            "Invalid file_pattern: use a glob of path characters only, "
            "such as '*.py' or 'src/**/*.ts'"
        )
    # ripgrep reads a trailing '/' as "directories only" and so matches no
    # file, while the built-in matcher drops the slash and matches files:
    # refused, so every backend reads a pattern the same way (#132 review).
    if file_pattern.endswith("/"):
        base = file_pattern.rstrip("/")
        if not base:
            hint = "*"
        else:
            hint = base if base.endswith("**") else base + "/**"
        raise ValueError(
            "Invalid file_pattern: a trailing '/' is not supported; for the files "
            f"below a folder use '{hint}', such as 'src/**'"
        )
    # ripgrep drops one leading '/' (anchoring the glob at the root) and
    # reads a second as part of the path, so '//src/*.py' matches nothing,
    # while the built-in and API filters strip every leading '/': refused,
    # so every backend reads a pattern the same way (#132 review).
    if file_pattern.startswith("//"):
        raise ValueError(
            "Invalid file_pattern: repeated leading '/' is not supported; use "
            f"'/{file_pattern.lstrip('/')}', such as '/src/*.py'"
        )
    # ripgrep refuses a descending range such as '[z-a]', where the built-in
    # matcher would silently match nothing. Ranges keep their original
    # endpoints in every backend, so '[Z-a]' (ascending as written) is
    # accepted, as ripgrep accepts it (#132 review).
    for segment in file_pattern.split("/"):
        # ripgrep refuses an unclosed class such as '[ab.py', which the
        # built-in matcher would read as a literal '[' (#132 review).
        if _has_unclosed_class(segment):
            raise ValueError(
                "Invalid file_pattern: a character class must close, "
                "such as '[ab].py', not '[ab.py'"
            )
        # ripgrep reads a chained range '[a-c-e]' as 'a-e', the built-in
        # and API filters as 'a-c', '-' and 'e': refused (#132 review).
        if _has_chained_range(segment):
            raise ValueError(
                "Invalid file_pattern: chained character ranges such as '[a-c-e]' "
                "are not supported; use one range, such as '[a-e]'"
            )
        for token in _glob_tokens(segment):
            if isinstance(token, tuple) and any(
                    lo > hi for lo, hi in token[1]):
                raise ValueError(
                    "Invalid file_pattern: a character range must ascend, "
                    "such as '[a-z]', not '[z-a]'"
                )
            # ripgrep's class would match the '/' between folders, which
            # the per-segment built-in and API filters never do (#132
            # review).
            if isinstance(token, tuple) and not token[0] and any(
                    lo <= "/" <= hi for lo, hi in token[1]):
                raise ValueError(
                    "Invalid file_pattern: a character range must not include '/', "
                    "such as '[.-0]'; list the characters instead, such as '[.0]'"
                )


def _github_qualifiers(file_pattern: str) -> List[str]:
    """Best-effort GitHub code-search qualifiers for a glob. They only narrow
    what the API returns: every result is still filtered with _glob_matches,
    so a qualifier is sent only where it cannot exclude a matching file
    (#132 review)."""
    if file_pattern == "*":
        return []
    directory, _, name = file_pattern.strip("/").rpartition("/")
    qualifiers: List[str] = []
    # The literal directories before the first wildcard segment.
    literal: List[str] = []
    for segment in directory.split("/") if directory else []:
        if any(c in segment for c in "*?[]"):
            break
        literal.append(segment)
    if literal:
        qualifiers.append("path:" + "/".join(literal))
    # A literal file name only: GitHub's filename: qualifier takes no glob
    # syntax, so a wildcard name ('*.py', 'a?.py', '[ab].py') is left to the
    # local _glob_matches filter (#132 review).
    if name and not any(c in name for c in "*?[]"):
        qualifiers.append(f"filename:{name}")
    return qualifiers


def has_utf16_bom(data: bytes) -> bool:
    """True when ``data`` starts with a UTF-16 byte-order mark (FF FE 00 00
    is UTF-32, not UTF-16). Ripgrep reads such a file as UTF-16 text."""
    return data[:2] in (b"\xff\xfe", b"\xfe\xff") and data[:4] != b"\xff\xfe\0\0"


def decode_file_text(data: bytes, errors: str = "replace") -> str:
    """A repository file's bytes as text, decoded as the built-in search
    does: UTF-16 when it has a byte-order mark, UTF-8 otherwise, so file
    reads and search line numbers agree (#132 review)."""
    if has_utf16_bom(data):
        return data.decode("utf-16", errors=errors)
    return data.decode("utf-8", errors=errors)


def _rg_data_text(value) -> Tuple[str, str, bool]:
    """An ``rg --json`` data field: ``{"text": ...}``, or ``{"bytes":
    <base64>}`` when the path or line is not valid UTF-8. Returns (display
    text, identity key, whether bytes had to be replaced). The key keeps two
    paths apart when they display the same after replacement (#132 review)."""
    if not isinstance(value, dict):
        return "", "", False
    text = value.get("text")
    if isinstance(text, str):
        return text, "t:" + text, False
    raw = value.get("bytes")
    if isinstance(raw, str):
        data = base64.b64decode(raw)
        try:
            return data.decode("utf-8"), "b:" + raw, False
        except UnicodeDecodeError:
            return data.decode("utf-8", errors="replace"), "b:" + raw, True
    return "", "", False


# A GitHub search qualifier ('in:file', 'path:src', '-language:go') or a
# boolean operator: not text to look for in a fragment.
_API_QUALIFIER_RE = re.compile(
    r"-?(?:in|path|filename|extension|language|repo|org|user|size|fork|is|"
    r"symbol|content|enterprise):(?!:)\S*",
    re.IGNORECASE,
)
_API_OPERATORS = ("AND", "OR", "NOT")
# A qualifier with a quoted value (path:"a b"), a quoted phrase, or a word.
_API_TOKEN_RE = re.compile(r'-?[A-Za-z]+:"[^"]*"|"[^"]*"|\S+')
# Characters GitHub's code search ignores in a query: a fragment it returns
# for "needle()" may hold only "needle(value)".
_API_IGNORED_PUNCT_RE = re.compile(r"""[.,:;/\\`'"=*!?#$&+^|~<>(){}\[\]@]+""")


def _query_terms(query: str) -> List[str]:
    """The query with qualifiers and operators stripped: the remaining text
    as one phrase first, then each quoted phrase or word, then the words
    inside those phrases. A quoted phrase is one term, so an operator word
    inside it ("foo NOT bar") stays literal text (#144 review). Last come
    those terms with the punctuation GitHub ignores taken out, so a
    fragment matched without it still finds its line (#144 review)."""
    units: List[str] = []
    phrase_words: List[str] = []
    for token in _API_TOKEN_RE.findall(query):
        if token.startswith('"'):
            text = " ".join(token.strip('"').split())
            if text:
                units.append(text)
                phrase_words.extend(text.split())
            continue
        if _API_QUALIFIER_RE.match(token) or token in _API_OPERATORS:
            continue
        word = token.strip('"()')
        if word:
            units.append(word)
    literal = [" ".join(units)] + units + phrase_words
    normalized: List[str] = []
    for term in literal:
        text = " ".join(_API_IGNORED_PUNCT_RE.sub(" ", term).split())
        if text != term:
            normalized.append(text)
            normalized.extend(text.split())
    terms: List[str] = []
    for term in literal + normalized:
        if term and term not in terms:
            terms.append(term)
    return terms


def _fragment_match_line(fragment: str, matches, terms: List[str]) -> Optional[int]:
    """Index of the fragment line holding the match: from GitHub's
    text_matches ``matches[].indices`` (checked against ``matches[].text``)
    or that text, else the first line holding a query term; None if no
    line does."""
    for m in matches if isinstance(matches, list) else []:
        if not isinstance(m, dict):
            continue
        text = m.get("text") if isinstance(m.get("text"), str) else ""
        indices = m.get("indices")
        if (isinstance(indices, list) and len(indices) == 2
                and all(isinstance(x, int) for x in indices)
                and 0 <= indices[0] < indices[1] <= len(fragment)
                and (not text
                     or fragment[indices[0]:indices[1]].casefold() == text.casefold())):
            return fragment.count("\n", 0, indices[0])
        # The indices are missing or point elsewhere: find the matched text
        # (a literal, case-insensitive search; offsets stay the fragment's).
        found = re.search(re.escape(text), fragment, re.IGNORECASE) if text else None
        if found:
            return fragment.count("\n", 0, found.start())
    lines = [line.casefold() for line in fragment.split("\n")]
    for term in terms:
        needle = term.casefold()
        for i, line in enumerate(lines):
            if needle in line:
                return i
    return None


class _RipgrepJsonParser:
    """Incremental reader of ``rg --json`` output, fed one line at a time.
    It keeps ``max_results`` matches; one more match sets ``truncated`` (so
    a full page is never reported as the exact total, #132 review), and
    ``done`` turns true once that extra match is seen and the kept matches'
    after-context is in, so the caller can stop ripgrep without reading the
    rest. Without an extra match, reading goes on to the end of the output.
    ``notes`` collects caveats to show with the results."""

    def __init__(self, max_results: int, context_lines: int):
        self.max_results = max_results
        self.context_lines = max(context_lines, 0)
        self.results: List[SearchResult] = []
        self.truncated = False
        self.done = max_results <= 0
        self.notes: List[str] = []
        # Identity key of each kept result's file (parallel to results).
        self._keys: List[str] = []
        self._path: Optional[str] = None
        # Recent lines as (line number, text): only those inside a match's
        # before-context window become its context_before (#132 review).
        self._before: Deque[Tuple[int, str]] = deque(maxlen=self.context_lines)

    def feed(self, raw) -> bool:
        """Take one JSON line (bytes or str); return ``done``."""
        if self.done:
            return True
        try:
            msg = json.loads(raw)
            kind = msg.get("type")
            data = msg.get("data") or {}
            if kind in ("match", "context"):
                path, key, path_replaced = _rg_data_text(data.get("path"))
                # ripgrep keeps the './' of the explicit '.' search path:
                # dropped, so a result path opens with get_file_content
                # (which refuses '.' segments) (#132 review).
                # ripgrep on Windows prints '.\src\main.py': forward
                # slashes first, as the file tool expects (#132 review).
                if os.sep != "/":
                    path = path.replace(os.sep, "/")
                if path.startswith("./"):
                    path = path[2:]
                number = int(data.get("line_number") or 0)
                text, _, text_replaced = _rg_data_text(data.get("lines"))
                text = text.strip()
        except Exception as e:  # malformed or partial line
            log.debug(f"Failed to parse ripgrep line: {e}")
            return False
        full = len(self.results) >= self.max_results
        if kind in ("begin", "end"):
            # A file boundary closes every open after-context window.
            self._path = None
            self._before.clear()
            self.done = self.truncated
            return self.done
        if kind not in ("match", "context"):
            return False
        if (path_replaced or text_replaced) and RG_UNDECODABLE_NOTE not in self.notes:
            self.notes.append(RG_UNDECODABLE_NOTE)
        if key != self._path:
            self._path = key
            self._before.clear()
        # After-context of earlier matches whose window this line is in.
        for prior, prior_key in zip(reversed(self.results), reversed(self._keys)):
            gap = number - prior.line_number
            if prior_key != key or gap > self.context_lines:
                break
            if gap >= 1:
                prior.context_after.append(text)
        if full:
            if kind == "match":
                self.truncated = True  # a match past max_results exists
            if self.truncated:
                # Stop once the last kept match's after-context is complete;
                # the extra match's own context is never waited for.
                last = self.results[-1]
                self.done = (self._keys[-1] != key
                             or number - last.line_number >= self.context_lines)
            return self.done
        if kind == "match":
            self.results.append(SearchResult(
                file_path=path,
                line_number=number,
                line_content=text,
                context_before=[
                    t for n, t in self._before
                    if number - self.context_lines <= n < number
                ],
                context_after=[],
                match_score=1.0,
            ))
            self._keys.append(key)
        self._before.append((number, text))
        return self.done


class RepoSearchManager:
    """Manages code search operations across repositories."""

    def __init__(self, cache_manager: RepoCacheManager, github_token: Optional[str] = None):
        """Initialize the search manager.

        Args:
            cache_manager: Cache manager for storing search results and clones
            github_token: Explicit token override. When omitted, each request
                resolves a per-owner token via resolve_github_token(), which
                falls back to the legacy GITHUB_TOKEN itself. Do not default
                this to GITHUB_TOKEN here — that would shadow the per-owner
                fine-grained tokens and keep using a revoked classic PAT.
        """
        self.cache_manager = cache_manager
        self.github_token = github_token
        self.api_base_url = "https://api.github.com"

    async def search_codebase(
        self,
        repo_owner: str,
        repo_name: str,
        query: str,
        file_pattern: str = "*",
        search_type: str = "code",
        max_results: int = 5,
        context_lines: int = 3,
        use_cache: bool = True,
        require_public: bool = False,
        expected_repo_id: Optional[int] = None,
        cache_binding: Optional[str] = None,
        indexed_repo_id: Optional[int] = None,
    ) -> SearchResponse:
        """Search code in a repository.

        Args:
            repo_owner: Repository owner
            repo_name: Repository name
            query: Search query (code snippet, function name, pattern, etc.)
            file_pattern: File pattern filter (e.g., '*.py', 'src/**/*.ts')
            search_type: Type of search ('code', 'symbols', 'docs')
            max_results: Maximum number of results to return
            context_lines: Number of lines to show before/after match
            use_cache: Read and write the shared (owner/repo-keyed) cache.
                False for repos that need a per-user grant (#128).
            require_public: The caller is authorized only because the row is
                public. Never use a token then: search the anonymous clone,
                which can only hold public content (#128).
            expected_repo_id: For a row read under a grant: the GitHub
                repository id the grant was issued for. Only the API search
                runs, and every result must come from that id
                (RepositoryIdentityError otherwise); there is no fallback to
                the anonymous clone, which is found by name (#128 review).
            cache_binding: The indexed repository's generation (GitHub id and
                visibility version), part of the cache key: a search that
                started before a rebuild or visibility change writes under its
                old generation's key, which no later read uses, so the
                cleanup need not wait for it (#132 review).
            indexed_repo_id: The GitHub id the indexed row records. A new or
                refreshed anonymous search clone must be of that repository
                (RepositoryIdentityError otherwise); a recent checkout is
                reused without a GitHub check (#132 review).

        Returns:
            SearchResponse with results and metadata
        """
        validate_file_pattern(file_pattern)
        # Granted (restricted) rows search through the API with the token,
        # whatever the search type: the local search clone is anonymous, so
        # it cannot hold a private repository.
        from app.github_issues import resolve_github_token
        api_token = self.github_token or resolve_github_token(f"{repo_owner}/{repo_name}")
        # One key, from every parameter that shapes the results, for both the
        # cache read and the cache write (#132 review). The backend is part
        # of it: a local result (no token yet, or a failed API search) is
        # never read back while the API can run, so a token that becomes
        # available, or an API that recovers, is used at once (#132 review).
        key_args = (repo_owner, repo_name, query, file_pattern, search_type,
                    max_results, context_lines)
        key_kwargs = dict(
            require_public=require_public, expected_repo_id=expected_repo_id,
            cache_binding=cache_binding, indexed_repo_id=indexed_repo_id,
        )
        api_route = expected_repo_id is not None or bool(api_token and not require_public)
        api_key = self._get_search_cache_key(*key_args, **key_kwargs, backend="api")
        # The local engine is part of the local key: the built-in search
        # reads a query as literal text where ripgrep reads a regex, so a
        # built-in result is never served once ripgrep is available (and
        # the reverse). The ripgrep key is unchanged (#132 review).
        local_key = self._get_search_cache_key(
            *key_args, **key_kwargs,
            backend=None if shutil.which("rg") else "builtin",
        )
        # An ID-bound (granted) search needs a usable token before anything
        # is returned, cached results included: once the token is gone a
        # shared-cache hit would still serve credentialed snippets
        # (CWE-863, #132 review).
        if expected_repo_id is not None and not (api_token and not require_public):
            raise RuntimeError(
                f"{repo_owner}/{repo_name} can only be searched through the GitHub API "
                "with a token, which is not available"
            )
        # Check cache first
        cached_results = None
        if use_cache:
            cached_results = await self._get_cached_results(
                api_key if api_route else local_key)
        if cached_results:
            log.info(f"Returning cached search results for {repo_owner}/{repo_name}")
            return cached_results

        if api_token and not require_public:
            try:
                results = await self._search_via_github_api(
                    repo_owner, repo_name, query, file_pattern, max_results, context_lines,
                    expected_repo_id=expected_repo_id,
                )
                if use_cache:
                    await self._cache_results(api_key, results)
                return results
            except RepositoryIdentityError:
                raise
            except Exception as e:
                if expected_repo_id is not None:
                    raise
                log.warning(f"GitHub API search failed, falling back to local: {e}")

        # Fallback to local ripgrep search
        identity = {} if indexed_repo_id is None else {"indexed_repo_id": indexed_repo_id}
        results = await self._search_via_ripgrep(
            repo_owner, repo_name, query, file_pattern, max_results, context_lines,
            **identity,
        )
        # A file the built-in search could not read may hold matches: not
        # cached, so the next search reads it again (#132 review).
        if use_cache and BUILTIN_UNREADABLE_NOTE not in (getattr(results, "notes", None) or []):
            # Written under the engine that produced the results, not the one
            # seen before the clone wait: ripgrep may have come or gone
            # meanwhile, and a literal built-in result must never be served
            # as a ripgrep (regex) one, or the reverse (#132 review).
            method = getattr(results, "search_method", None)
            if method in ("local_builtin", "local_ripgrep"):
                local_key = self._get_search_cache_key(
                    *key_args, **key_kwargs,
                    backend="builtin" if method == "local_builtin" else None,
                )
            await self._cache_results(local_key, results)
        return results

    async def _search_via_github_api(
        self,
        repo_owner: str,
        repo_name: str,
        query: str,
        file_pattern: str,
        max_results: int,
        context_lines: int,
        expected_repo_id: Optional[int] = None,
    ) -> SearchResponse:
        """Search using GitHub Code Search API.

        GitHub API query syntax:
        - Basic: 'query repo:owner/name'
        - File filter: 'query repo:owner/name path:src/*.py'
        - Language: 'query repo:owner/name language:python'
        """
        # Build GitHub search query. The pattern becomes path:/filename:
        # qualifiers below, so it must not carry terms of its own.
        validate_file_pattern(file_pattern)
        from app.github_issues import NARROWING_CODE_QUALIFIERS, literal_search_terms

        literal = literal_search_terms(query, NARROWING_CODE_QUALIFIERS)
        search_query = f"{literal} repo:{repo_owner}/{repo_name}"
        # The qualifiers narrow the API's results as far as GitHub's syntax
        # allows; the glob itself is applied to every result below.
        filtered = file_pattern != "*"
        for qualifier in _github_qualifiers(file_pattern):
            search_query += f" {qualifier}"

        from app.github_issues import resolve_github_token
        api_token = self.github_token or resolve_github_token(f"{repo_owner}/{repo_name}")
        headers = {
            "Authorization": f"Bearer {api_token}",
            "Accept": "application/vnd.github.v3.text-match+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

        url = f"{self.api_base_url}/search/code"
        params = {
            "q": search_query,
            # GitHub's max is 100. Unfiltered we ask for max_results (at most
            # 30); a filtered search asks for a full page, so out-of-scope
            # files dropped below do not use up the result slots.
            "per_page": 100 if filtered else min(max_results, 30),
        }

        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=headers, params=params) as response:
                if response.status == 403:
                    rate_limit = response.headers.get("X-RateLimit-Remaining", "0")
                    raise Exception(f"GitHub API rate limit exceeded (remaining: {rate_limit})")
                elif response.status != 200:
                    raise Exception(f"GitHub API returned status {response.status}")

                data = await response.json()
                total_count = data.get("total_count", 0)
                items = data.get("items", [])
                if expected_repo_id is not None:
                    # The query names the repository; GitHub reports which
                    # one each result really came from (#128 review).
                    for item in items:
                        found = (item.get("repository") or {}).get("id") if isinstance(
                            item, dict) else None
                        if found != expected_repo_id:
                            raise RepositoryIdentityError(
                                f"a result came from GitHub repository id {found}, "
                                f"not {expected_repo_id}"
                            )
                else:
                    # No recorded id: the result must name this repository.
                    # A mismatch fails the search (search_codebase re-raises
                    # RepositoryIdentityError rather than falling back).
                    own_name = f"{repo_owner}/{repo_name}".lower()
                    for item in items:
                        found_name = (item.get("repository") or {}).get("full_name") if isinstance(
                            item, dict) else None
                        if str(found_name or "").lower() != own_name:
                            raise RepositoryIdentityError(
                                f"a result came from GitHub repository {found_name!r}, "
                                f"not {own_name}"
                            )
                notes: List[str] = []
                # GitHub stopped searching early (a timeout): its total_count
                # and items are whatever it found by then, so the count is a
                # lower bound whatever the filtering below decides
                # (#132 review).
                incomplete = bool(data.get("incomplete_results"))
                if incomplete:
                    notes.append(API_INCOMPLETE_NOTE)
                # Another page of matching files exists that was not read,
                # whatever the snippet cap below decides (#132 review).
                truncated = incomplete or len(items) < total_count
                # Unfiltered, the page is sized by max_results (up to 30), so
                # files past it were dropped by the cap, not by pagination.
                cap_sized_page = not filtered and max_results <= 30
                if filtered:
                    # Only files the glob matches (the same matcher as the
                    # built-in search), checked after the identity check
                    # above has seen every item (#132 review).
                    page_complete = len(items) >= total_count
                    items = [
                        item for item in items
                        if isinstance(item, dict) and isinstance(item.get("path"), str)
                        and _glob_matches(item["path"], file_pattern)
                    ]
                    if page_complete:
                        total_count = len(items)
                        truncated = incomplete
                    else:
                        # GitHub has more results than one page: how many of
                        # those match the glob is unknown.
                        total_count = len(items)
                        truncated = True
                        notes.append(API_FIRST_PAGE_NOTE)

                # Convert GitHub results to SearchResult objects. One file
                # can carry several text_matches fragments, so the cap is
                # applied per result, not per file; an omitted fragment
                # marks the page truncated (#132 review).
                results: List[SearchResult] = []
                cap = max(max_results, 0)
                omitted = False
                # The terms GitHub searched for, not the raw request: a
                # user's NOT is a literal term there, so the snippet
                # fallback must look for it too (#144 review).
                terms = _query_terms(literal)
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    file_path = item.get("path", "")

                    # GitHub returns text_matches with highlighted content
                    text_matches = item.get("text_matches") or []
                    for match in text_matches:
                        # Only file content is source: a "path" match is the
                        # file's name, so the file counts toward matching
                        # files but gives no snippet (#132 review).
                        if not isinstance(match, dict) or match.get("property") != "content":
                            continue
                        fragment = match.get("fragment")
                        if not isinstance(fragment, str):
                            continue
                        lines = fragment.split("\n")
                        # The line GitHub's match metadata points at, not the
                        # request text, which may carry qualifiers such as
                        # in:file (#132 review).
                        i = _fragment_match_line(fragment, match.get("matches"), terms)
                        if i is None:
                            continue
                        if len(results) >= cap:
                            omitted = True
                            break
                        results.append(SearchResult(
                            file_path=file_path,
                            # Fragment-relative, not the file's line: GitHub
                            # gives no source position, so tools.py shows no
                            # line for github_api results (#132 review).
                            line_number=i + 1,
                            line_content=lines[i].strip(),
                            context_before=lines[max(0, i - context_lines):i],
                            context_after=lines[i + 1:i + 1 + context_lines],
                            match_score=1.0,
                        ))
                    if omitted:
                        break
                # Unread files are put down to the cap only when GitHub filled
                # the cap-sized page; a short page (an incomplete search) says
                # nothing about the cap. A dropped snippet always does
                # (#132 review).
                page_filled = cap_sized_page and len(items) >= max_results
                capped = omitted or (
                    page_filled and len(items) < total_count and len(results) >= cap)
                if omitted:
                    truncated = True
                if expected_repo_id is not None:
                    # A restricted search cannot fall back to the local
                    # clone: say what GitHub's search leaves out (#132 review).
                    notes.append(API_COVERAGE_NOTE)

                return SearchResponse(
                    query=query,
                    repo_owner=repo_owner,
                    repo_name=repo_name,
                    results=results,
                    total_count=total_count,
                    search_method="github_api",
                    truncated=truncated,
                    capped=capped,
                    notes=notes,
                )

    async def _search_via_ripgrep(
        self,
        repo_owner: str,
        repo_name: str,
        query: str,
        file_pattern: str,
        max_results: int,
        context_lines: int,
        indexed_repo_id: Optional[int] = None,
    ) -> SearchResponse:
        """Search the local (anonymous) clone with ripgrep, or with the
        built-in search when ripgrep is not installed.

        The search-clone lock is held from the clone check to the end of the
        search, so a concurrent rebuild or promotion cannot delete or replace
        the checkout while it is read (#128).

        ``indexed_repo_id``: see search_codebase.
        """
        from app.repo_knowledge import search_clone_lock

        repo_path = self._search_clone_path(repo_owner, repo_name)
        if repo_path is None:
            raise RuntimeError(f"Invalid repository {repo_owner}/{repo_name}")
        identity = {} if indexed_repo_id is None else {"indexed_repo_id": indexed_repo_id}
        # Clone (or refresh) in a shielded task: a cancelled caller leaves it
        # running, and a later call joins it or finds the checkout ready.
        prepared = await asyncio.shield(
            self._prepare_search_clone(repo_owner, repo_name, repo_path, **identity)
        )
        if prepared is None:
            # Every caller that joined this preparation gets its failure; none
            # of them starts another clone.
            raise RuntimeError(f"Failed to clone repository {repo_owner}/{repo_name}")
        async with search_clone_lock(repo_owner, repo_name):
            # Re-check under the lock: a rebuild may have dropped it meanwhile.
            cloned = await self._ensure_repo_cloned_locked(
                repo_owner, repo_name, repo_path, **identity
            )
            if not cloned or not cloned.is_dir():
                raise RuntimeError(f"Failed to clone repository {repo_owner}/{repo_name}")
            return await self._search_checkout(
                cloned, repo_owner, repo_name, query, file_pattern, max_results, context_lines
            )

    def _prepare_search_clone(
        self, repo_owner: str, repo_name: str, repo_path: Path,
        indexed_repo_id: Optional[int] = None,
    ) -> "asyncio.Task[Optional[Path]]":
        """The task that clones or refreshes the search checkout, shared by
        concurrent callers and not cancelled with any of them."""
        from app.repo_knowledge import search_clone_lock

        # The expected id is part of the key: a caller expecting another
        # repository never joins a clone that was checked against this one.
        # So is the checkout path: a manager with another cache root never
        # joins (and inherits the failure of) one for a different checkout
        # (#132 review).
        key = f"{repo_owner}/{repo_name}".lower()
        if indexed_repo_id is not None:
            key += f"#{indexed_repo_id}"
        key += "@" + os.path.normcase(os.path.abspath(repo_path))
        identity = {} if indexed_repo_id is None else {"indexed_repo_id": indexed_repo_id}
        task = _CLONE_TASKS.get(key)
        if task is None or task.done():
            async def run() -> Optional[Path]:
                async with search_clone_lock(repo_owner, repo_name):
                    return await self._ensure_repo_cloned_locked(
                        repo_owner, repo_name, repo_path, **identity
                    )

            task = asyncio.ensure_future(run())
            _CLONE_TASKS[key] = task

            def _done(t: "asyncio.Task[Optional[Path]]") -> None:
                if _CLONE_TASKS.get(key) is t:
                    del _CLONE_TASKS[key]
                if not t.cancelled() and t.exception() is not None:
                    log.warning(
                        "Search clone of %s/%s failed: %s", repo_owner, repo_name, t.exception()
                    )

            task.add_done_callback(_done)
        return task

    async def _search_checkout(
        self,
        repo_path: Path,
        repo_owner: str,
        repo_name: str,
        query: str,
        file_pattern: str,
        max_results: int,
        context_lines: int,
    ) -> SearchResponse:
        """Search one checkout (the caller holds the search-clone lock). A
        query ripgrep cannot parse as a regular expression is searched once
        more as plain text, and the response says so."""
        try:
            return await self._search_checkout_once(
                repo_path, repo_owner, repo_name, query, file_pattern,
                max_results, context_lines)
        except _RegexParseError:
            log.info("ripgrep could not parse the query as a regex; retrying as plain text")
            response = await self._search_checkout_once(
                repo_path, repo_owner, repo_name, query, file_pattern,
                max_results, context_lines, literal=True)
            response.notes = [RG_LITERAL_RETRY_NOTE, *(response.notes or [])]
            return response

    async def _search_checkout_once(
        self,
        repo_path: Path,
        repo_owner: str,
        repo_name: str,
        query: str,
        file_pattern: str,
        max_results: int,
        context_lines: int,
        literal: bool = False,
    ) -> SearchResponse:
        """One search of a checkout. ``literal`` matches the query as plain
        text (ripgrep's --fixed-strings)."""
        rg = shutil.which("rg")
        if rg is None:
            log.warning("ripgrep (rg) is not installed; using the built-in repository search")
            stop = threading.Event()
            notes: List[str] = []
            worker = asyncio.ensure_future(asyncio.to_thread(
                self._search_files_python, repo_path, query, file_pattern,
                max_results, context_lines, stop, notes,
            ))
            try:
                results = await asyncio.shield(worker)
            except asyncio.CancelledError:
                # Stop the worker and let it exit before the caller releases
                # the search-clone lock (a rebuild may delete the checkout).
                stop.set()
                while not worker.done():
                    try:
                        await asyncio.shield(worker)
                    except asyncio.CancelledError:
                        continue
                    except BaseException:
                        break
                raise
            # The worker returns one match more than max_results when more
            # exist: then the page is truncated, not the exact total.
            truncated = len(results) > max_results
            results = results[:max(max_results, 0)]
            return SearchResponse(
                query=query,
                repo_owner=repo_owner,
                repo_name=repo_name,
                results=results,
                total_count=len(results),
                search_method="local_builtin",
                truncated=truncated,
                capped=truncated,  # only the cap stops a local search
                notes=notes,
            )

        # Query and glob are attached to their options (--regexp=, --glob=)
        # and the path follows "--", so a value starting with "-" is never
        # read as a ripgrep option (e.g. "-f/path" reading a host file).
        # --no-config: no RIPGREP_CONFIG_PATH inherited from the service's
        # environment can change the search; --no-follow: a symlink in the
        # checkout is never followed out of it (#132 review).
        # --hidden --no-ignore: the same file scope as the built-in search,
        # which reads every checked-out file (hidden ones such as
        # .github/workflows/*.yml, and files a .gitignore or .ignore would
        # skip) except .git; '--glob=!.git' comes last so it wins over the
        # caller's glob (#132 review).
        rg_args = [
            rg,
            "--no-config",
            "--no-follow",
            "--hidden",
            "--no-ignore",
            "--json",
            f"--context={context_lines}",
            "--ignore-case",
            "--no-heading",
            *(["--fixed-strings"] if literal else []),
            f"--regexp={query}",
            # ripgrep's --glob is case-sensitive; the built-in matcher and
            # the API filter (_glob_matches) are not, so every backend
            # selects the same files (#132 review).
            "--glob-case-insensitive",
        ]
        if file_pattern != "*":
            rg_args.append(f"--glob={_ripgrep_glob(file_pattern)}")
        rg_args.extend(["--glob=!.git", "--", "."])

        # rg's JSON output is read line by line and reading stops once
        # max_results matches (with their context) are in, so a common term
        # in a big checkout is never buffered whole. stderr is drained
        # concurrently (a full pipe cannot block rg) and only its first
        # _RG_STDERR_KEEP bytes are kept (#132 review).
        # A failure raises: it must never be cached as "no matches".
        proc = await asyncio.create_subprocess_exec(
            *rg_args,
            cwd=repo_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            limit=_RG_MAX_LINE_BYTES,
        )
        stderr_head = bytearray()

        async def drain_stderr() -> None:
            while True:
                chunk = await proc.stderr.read(65536)
                if not chunk:
                    return
                room = _RG_STDERR_KEEP - len(stderr_head)
                if room > 0:
                    stderr_head.extend(chunk[:room])

        drain = asyncio.ensure_future(drain_stderr())
        # Retrieve a failure so it is never logged as an unhandled exception.
        drain.add_done_callback(lambda t: t.cancelled() or t.exception())
        parser = _RipgrepJsonParser(max_results, context_lines)
        notes: List[str] = []
        # Whether this call stopped rg (kill below): only then is an exit by
        # a signal expected (#132 review).
        stopped_by_us = False
        try:
            while not parser.done:
                try:
                    line = await proc.stdout.readline()
                except ValueError:
                    # A JSON line over the limit: the reader drops it, and
                    # its remainder fails to parse and is skipped. Say so
                    # once: a match on that line is missing (#132 review).
                    if _RG_SKIPPED_NOTE not in notes:
                        notes.append(_RG_SKIPPED_NOTE)
                    continue
                if not line:
                    break
                parser.feed(line)
            if not parser.done:
                returncode = await proc.wait()
                await drain
                if returncode not in (0, 1):  # 0 = matches found, 1 = no matches
                    error_msg = bytes(stderr_head).decode("utf-8", errors="replace")
                    if not literal and "regex parse error" in error_msg:
                        raise _RegexParseError()
                    log.error(f"ripgrep search failed: {error_msg}")
                    raise RuntimeError("Local repository search failed")
        finally:
            # Enough results, a failure, or cancelled (tool deadline): stop
            # rg and reap it before the caller releases the search-clone
            # lock, so nothing still reads the checkout when a rebuild
            # deletes it.
            loop = asyncio.get_running_loop()
            deadline = loop.time() + _RG_DRAIN_SECONDS
            # Read stdout to its end (discarding it) so the pipe transport
            # is closed before returning, within a bound (#132 review). The
            # drain starts before the wait: on CPython 3.12 wait() can stay
            # pending until the pipes close, and a paused stdout would hold
            # the checkout lock for the whole wait timeout.
            drain_out: Optional["asyncio.Future[None]"] = None
            if not proc.stdout.at_eof():
                async def drain_stdout() -> None:
                    while await proc.stdout.read(65536):
                        pass

                drain_out = asyncio.ensure_future(drain_stdout())
                drain_out.add_done_callback(lambda t: t.cancelled() or t.exception())
            # A cancellation that arrives while the killed rg is reaped is
            # held until rg exits (or the 5 s bound passes), then re-raised:
            # the caller must not release the lock while rg still runs
            # (#132 review).
            cancelled = False
            try:
                if proc.returncode is None:
                    try:
                        proc.kill()
                        stopped_by_us = True
                    except ProcessLookupError:
                        pass
                    reap = asyncio.ensure_future(proc.wait())
                    reap.add_done_callback(lambda t: t.cancelled() or t.exception())
                    kill_deadline = loop.time() + 5
                    while not reap.done():
                        remaining = kill_deadline - loop.time()
                        if remaining <= 0:
                            log.warning("ripgrep did not exit within 5 s of being killed")
                            break
                        try:
                            await asyncio.wait({reap}, timeout=remaining)
                        except asyncio.CancelledError:
                            cancelled = True
                if drain_out is not None:
                    try:
                        await asyncio.wait_for(
                            drain_out, timeout=max(deadline - loop.time(), 0))
                    except asyncio.TimeoutError:
                        log.warning(
                            "ripgrep's output did not close within %s s", _RG_DRAIN_SECONDS)
                    except Exception as e:  # the pipe broke: nothing left to read
                        log.debug(f"Draining ripgrep's output failed: {e}")
            finally:
                if drain_out is not None and not drain_out.done():
                    drain_out.cancel()
                if not drain.done():
                    drain.cancel()
            if cancelled:
                raise asyncio.CancelledError()

        if parser.done and proc.returncode is not None and (
                proc.returncode > 1 or (proc.returncode < 0 and not stopped_by_us)):
            # The cap was reached, but rg had already ended on its own with
            # an error (2: e.g. a file it could not read) or a signal it was
            # not sent here, so its output is incomplete, as on the path
            # below the cap. Only the stop above may end rg with a signal (a
            # negative code; on Windows, code 1) (#132 review).
            error_msg = bytes(stderr_head).decode("utf-8", errors="replace")
            log.error(f"ripgrep search failed (exit {proc.returncode}): {error_msg}")
            raise RuntimeError("Local repository search failed")

        results = parser.results
        notes.extend(note for note in parser.notes if note not in notes)

        return SearchResponse(
            query=query,
            repo_owner=repo_owner,
            repo_name=repo_name,
            results=results,
            # A truncated page is max_results matches "and more", never the
            # exact total.
            total_count=len(results),
            search_method="local_ripgrep",
            truncated=parser.truncated,
            capped=parser.truncated,  # set only by a match past max_results
            notes=notes,
        )

    @staticmethod
    def _search_files_python(
        repo_path: Path,
        query: str,
        file_pattern: str,
        max_results: int,
        context_lines: int,
        stop: Optional[threading.Event] = None,
        notes: Optional[List[str]] = None,
    ) -> List[SearchResult]:
        """Built-in stand-in for ripgrep: case-insensitive search of the
        checkout's text files, skipping .git, symlinks and large or binary
        files. The query is matched as literal text (a substring of the
        whole line), never run as a regex (see BUILTIN_LITERAL_NOTE); when it
        has regex syntax, a note saying so is appended to ``notes``, as is
        BUILTIN_SKIPPED_NOTE when a file over the size limit is skipped.

        Returns up to ``max_results + 1`` matches: the extra one tells the
        caller that more than ``max_results`` exist (the search stops there)."""
        notes = notes if notes is not None else []
        if not _is_plain_literal(query):
            notes.append(BUILTIN_LITERAL_NOTE)
        needle = query.casefold()
        limit = max(max_results, 0) + 1
        results: List[SearchResult] = []
        def unreadable_dir(_err: OSError) -> None:
            # os.walk skips a directory it cannot list without calling the
            # per-file handler: its files may hold matches, so the count is
            # a lower bound, never an exact zero (#132 review).
            if BUILTIN_UNREADABLE_NOTE not in notes:
                notes.append(BUILTIN_UNREADABLE_NOTE)

        for root, dirs, files in os.walk(repo_path, onerror=unreadable_dir):
            dirs[:] = sorted(d for d in dirs if d != ".git")
            for name in sorted(files):
                if stop is not None and stop.is_set():
                    return results
                full = Path(root) / name
                rel = full.relative_to(repo_path).as_posix()
                if file_pattern != "*" and not _glob_matches(rel, file_pattern, local=True):
                    continue
                try:
                    if full.is_symlink():
                        continue
                    if full.stat().st_size > _PY_SEARCH_MAX_FILE_BYTES:
                        # A skipped file may hold matches: the count becomes
                        # a lower bound, never an exact zero (#132 review).
                        if BUILTIN_SKIPPED_NOTE not in notes:
                            notes.append(BUILTIN_SKIPPED_NOTE)
                        continue
                    data = full.read_bytes()
                except OSError:
                    # A selected file that cannot be read may hold matches:
                    # the count becomes a lower bound (#132 review).
                    if BUILTIN_UNREADABLE_NOTE not in notes:
                        notes.append(BUILTIN_UNREADABLE_NOTE)
                    continue
                if has_utf16_bom(data):
                    # UTF-16 with a byte-order mark: text, which ripgrep
                    # also reads as text; its NUL bytes do not make it
                    # binary (#132 review).
                    text = data.decode("utf-16", errors="replace")
                elif b"\0" in data[:8192]:
                    continue  # binary
                else:
                    text = data.decode("utf-8", errors="replace")
                # LF only, as ripgrep counts lines: splitlines() would also
                # break at form feeds and other separators and shift the
                # line numbers. A CRLF is one break; an unterminated last
                # line keeps its number (#132 review).
                lines = text.split("\n")
                if lines[-1] == "":
                    lines.pop()
                lines = [s[:-1] if s.endswith("\r") else s for s in lines]
                for i, line in enumerate(lines):
                    if stop is not None and stop.is_set():
                        return results
                    if needle not in line.casefold():
                        continue
                    results.append(SearchResult(
                        file_path=rel,
                        line_number=i + 1,
                        line_content=line.strip(),
                        context_before=[s.strip() for s in lines[max(0, i - context_lines):i]],
                        context_after=[s.strip() for s in lines[i + 1:i + 1 + context_lines]],
                        match_score=1.0,
                    ))
                    if len(results) >= limit:
                        return results
        return results

    def _parse_ripgrep_output(
        self, output: str, max_results: int, context_lines: int = 3
    ) -> List[SearchResult]:
        """Parse complete ripgrep JSON output into SearchResult objects."""
        parser = _RipgrepJsonParser(max_results, context_lines)
        for line in output.splitlines():
            if parser.feed(line):
                break
        return parser.results

    def _search_clone_path(self, repo_owner: str, repo_name: str) -> Optional[Path]:
        """The search clone's path, or None for an invalid or escaping name."""
        try:
            validate_repo_components(repo_owner, repo_name)
        except ValueError as e:
            log.error(f"Refusing to clone repository: {e}")
            return None
        repos_root = (self.cache_manager.cache_dir / SEARCH_CLONE_DIR).resolve()
        repo_path = search_clone_path(self.cache_manager.cache_dir, repo_owner, repo_name)
        if not repo_path.resolve().is_relative_to(repos_root):
            log.error(f"Clone path escapes cache root: {repo_path}")
            return None
        return repo_path

    async def _ensure_repo_cloned(self, repo_owner: str, repo_name: str) -> Optional[Path]:
        """Ensure repository is cloned locally, clone if necessary.

        Args:
            repo_owner: Repository owner
            repo_name: Repository name

        Returns:
            Path to cloned repository, or None if clone failed
        """
        from app.repo_knowledge import search_clone_lock

        repo_path = self._search_clone_path(repo_owner, repo_name)
        if repo_path is None:
            return None

        # Same lock as RepositoryKnowledge._drop_search_clone, so a clone is
        # never reused while it is being deleted (#128).
        async with search_clone_lock(repo_owner, repo_name):
            return await self._ensure_repo_cloned_locked(repo_owner, repo_name, repo_path)

    async def _ensure_repo_cloned_locked(
        self, repo_owner: str, repo_name: str, repo_path: Path,
        indexed_repo_id: Optional[int] = None,
    ) -> Optional[Path]:
        """_ensure_repo_cloned, with the search-clone lock held.

        ``indexed_repo_id``: a new clone is kept only when its HEAD commit is a
        commit of that repository id and GitHub reports that id for owner/repo
        (RepositoryIdentityError otherwise), and the admitted id is recorded
        with it. A recent checkout is reused without a GitHub request only
        when it records that same id; a checkout with no or another recorded
        id is admitted afresh (#132 review)."""

        # Check if already cloned (and pointing at the expected origin)
        if repo_path.exists():
            if (
                self._clone_is_fresh(repo_path)
                and (indexed_repo_id is None
                     or self._admitted_repo_id(repo_path) == indexed_repo_id)
                and await self._verify_clone_origin(repo_path, repo_owner, repo_name)
                # Again after the awaited origin check: the checkout may have
                # aged past the limit meanwhile (#132 review).
                and self._clone_is_fresh(repo_path)
            ):
                log.debug(f"Repository already cloned at {repo_path}")
                return repo_path
            log.warning(
                f"Existing clone at {repo_path} is out of date or does not match "
                f"{repo_owner}/{repo_name}; recloning"
            )
            # Kept until its replacement is cloned and admitted (below): a
            # replacement that is refused (say, a stale index naming another
            # id) leaves the checkout a later valid search reuses (#132
            # review). It is never returned to this caller.

        # Clone repository
        log.info(f"Cloning repository {repo_owner}/{repo_name}...")
        repo_path.parent.mkdir(parents=True, exist_ok=True)

        clone_url = f"https://github.com/{repo_owner}/{repo_name}.git"
        # Clone into a staging folder and move it into place only when git
        # succeeds: a timed-out or cancelled clone already has its origin set
        # and would otherwise be reused as a complete checkout. Staging has
        # its own root, so no repository name (such as "demo.partial") can
        # collide with another repository's staging folder.
        from app.repo_knowledge import SEARCH_CLONE_DIR, _rmtree_strict, _run_git
        staging = (
            self.cache_manager.cache_dir / f"{SEARCH_CLONE_DIR}.staging"
            / repo_owner.lower() / repo_name.lower()
        )
        try:
            if staging.exists():
                await _rmtree_strict(staging)
        except OSError as e:
            log.error(f"Could not clear search clone staging {staging}: {e}")
            return None
        staging.parent.mkdir(parents=True, exist_ok=True)
        try:
            # Always anonymous: no token and no host credential helpers, so
            # this clone (shared by every guild and user that searches the
            # repo) can only ever hold public content (#128).
            returncode, _stdout, stderr = await _run_git(
                ["clone", "--depth=1", clone_url, str(staging)],
                timeout=300,
                anonymous=True,
            )

            if returncode != 0:
                log.error(f"Failed to clone repository: {stderr.strip()[:500]}")
                return None

            if indexed_repo_id is not None:
                # Admission depends on what was cloned (#132 review):
                # 1. the checkout's HEAD commit must be a commit of the indexed
                #    repository, looked up by id (a commit outside its fork
                #    network is a definite mismatch);
                # 2. the name must still map to the indexed id;
                # 3. the checked-out branch's head in the indexed repository,
                #    looked up by id, must be that very commit. Commits are
                #    shared across a fork network but branch refs are not, so
                #    this binds the checkout to the indexed repository even if
                #    the name pointed at a fork during the clone and back after.
                # Any failure keeps nothing.
                await self._check_clone_commit(staging, repo_owner, repo_name, indexed_repo_id)
                await self._check_public_identity(repo_owner, repo_name, indexed_repo_id)
                await self._check_clone_branch_head(
                    staging, repo_owner, repo_name, indexed_repo_id)
                # Recorded before publishing, so the checkout never exists
                # without the id it was admitted for (#132 review).
                (staging / ".git" / SEARCH_CLONE_ID_MARKER).write_text(
                    str(indexed_repo_id), encoding="ascii")

            if repo_path.exists():
                # The replacement passed admission: only now does the old
                # checkout go (under the same search-clone lock).
                try:
                    await _rmtree_strict(repo_path)
                except OSError as e:
                    log.error(f"Could not remove mismatched clone {repo_path}: {e}")
                    return None
            staging.rename(repo_path)
            log.info(f"Successfully cloned repository to {repo_path}")
            return repo_path

        except RepositoryIdentityError:
            raise
        except Exception as e:
            log.error(f"Exception while cloning repository: {e}")
            return None
        finally:
            # Waits for the deletion even when cancelled, so the search-clone
            # lock is never released while a worker still deletes this path.
            if staging.exists():
                try:
                    await _rmtree_strict(staging)
                except OSError as e:
                    log.warning(f"Could not remove search clone staging {staging}: {e}")

    @staticmethod
    def _admitted_repo_id(repo_path: Path) -> Optional[int]:
        """The GitHub id the checkout was admitted for, or None when it
        records none (or the record cannot be read)."""
        try:
            text = (repo_path / ".git" / SEARCH_CLONE_ID_MARKER).read_text(encoding="ascii")
        except (OSError, UnicodeDecodeError):
            return None
        text = text.strip()
        return int(text) if text.isdigit() else None

    @staticmethod
    def _clone_is_fresh(repo_path: Path) -> bool:
        """True when the checkout is younger than SEARCH_CLONE_MAX_AGE_SECONDS
        (False when it cannot be read)."""
        try:
            mtime = repo_path.stat().st_mtime
        except OSError:
            return False
        return time.time() - mtime < SEARCH_CLONE_MAX_AGE_SECONDS

    async def _check_clone_commit(
        self, checkout: Path, repo_owner: str, repo_name: str, indexed_repo_id: int
    ) -> None:
        """Raise RepositoryIdentityError unless the checkout's HEAD commit is a
        commit of repository ``indexed_repo_id``: an anonymous
        ``GET /repositories/{id}/commits/{sha}`` must answer 200 with that sha.
        A 422 whose message says no commit was found, or a 200 for another
        sha, is a mismatch; any other 422 (GitHub also sends one for a
        throttled or invalid request) is inconclusive (#132 review). A 404
        is not: GitHub answers it anonymously for a repository that went
        private (or was deleted) with the same id, which a rebuild cannot
        fix, so it raises RuntimeError like a HEAD that cannot be read, a
        network error or any other status (inconclusive, fail closed; the
        checkout is refused without rebuild advice, #132 review). GitHub serves a commit of any repository in the same fork
        network, so the name's own id is checked too (_check_public_identity)
        and the checkout is bound by its branch head (_check_clone_branch_head)."""
        from app.repo_knowledge import _run_git
        try:
            returncode, stdout, _stderr = await _run_git(
                ["-C", str(checkout), "rev-parse", "--verify", "HEAD^{commit}"],
                timeout=30,
                anonymous=True,
            )
        except Exception as e:
            raise RuntimeError(f"Could not read the checkout's HEAD commit: {e}") from e
        sha = (stdout or "").strip().lower()
        if returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
            raise RuntimeError(
                f"Could not read the HEAD commit of the {repo_owner}/{repo_name} checkout")
        url = f"{self.api_base_url}/repositories/{indexed_repo_id}/commits/{sha}"
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=30),
            ) as session:
                async with session.get(
                    url, headers={"Accept": "application/vnd.github.v3+json"},
                ) as response:
                    status = response.status
                    data = await response.json() if status in (200, 422) else None
        except Exception as e:
            raise RuntimeError(
                f"Could not confirm that the {repo_owner}/{repo_name} checkout belongs to "
                f"the indexed repository: {e}"
            ) from e
        if status == 422:
            message = data.get("message") if isinstance(data, dict) else None
            if isinstance(message, str) and "no commit found" in message.lower():
                raise RepositoryIdentityError(
                    f"The {repo_owner}/{repo_name} checkout's commit {sha} is not a commit "
                    f"of the indexed repository id {indexed_repo_id} (HTTP 422)"
                )
            raise RuntimeError(
                f"Could not confirm that the {repo_owner}/{repo_name} checkout belongs to the "
                "indexed repository (GitHub answered HTTP 422 without naming a missing commit)"
            )
        found = data.get("sha") if isinstance(data, dict) else None
        if status == 200 and isinstance(found, str) and found.lower() == sha:
            return
        if status == 200 and not (
            isinstance(found, str) and re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", found)
        ):
            # A 200 without a valid sha names no commit: inconclusive, so
            # the checkout is refused without rebuild advice (#132 review).
            raise RuntimeError(
                f"Could not confirm that the {repo_owner}/{repo_name} checkout belongs to the "
                "indexed repository (GitHub's answer carried no commit sha)"
            )
        if status == 200:
            raise RepositoryIdentityError(
                f"The {repo_owner}/{repo_name} checkout's commit {sha} is not a commit of "
                f"the indexed repository id {indexed_repo_id} (HTTP {status})"
            )
        raise RuntimeError(
            f"Could not confirm that the {repo_owner}/{repo_name} checkout belongs to the "
            f"indexed repository (GitHub answered HTTP {status})"
        )

    async def _check_clone_branch_head(
        self, checkout: Path, repo_owner: str, repo_name: str, indexed_repo_id: int
    ) -> None:
        """Raise RuntimeError (inconclusive: the search fails closed and can be
        retried) unless the head of the checked-out branch in repository
        ``indexed_repo_id`` (an anonymous ``GET /repositories/{id}/git/ref/
        heads/{branch}``) is the checkout's HEAD commit. Branch refs belong to
        one repository, unlike commits, which GitHub serves for every
        repository of a fork network; a fork's branch therefore cannot pass.
        A branch that moved since the clone, or vanished, also fails here and
        is settled by the next clone; that is why no outcome of this check is
        reported as an identity mismatch (#132 review)."""
        from app.repo_knowledge import _run_git
        try:
            rc_sha, out_sha, _e1 = await _run_git(
                ["-C", str(checkout), "rev-parse", "--verify", "HEAD^{commit}"],
                timeout=30, anonymous=True,
            )
            rc_ref, out_ref, _e2 = await _run_git(
                ["-C", str(checkout), "symbolic-ref", "HEAD"],
                timeout=30, anonymous=True,
            )
        except Exception as e:
            raise RuntimeError(f"Could not read the checkout's branch: {e}") from e
        sha = (out_sha or "").strip().lower()
        # The full ref, not --short: git shortens refs/heads/main to
        # heads/main when a tag named main exists. Only the refs/heads/
        # prefix is removed, so release/v1 stays whole (#132 review).
        # Only the line ending is removed: a branch name may end in other
        # whitespace (such as U+00A0), which strip() would drop; refnames
        # never hold control characters (#132 review).
        full_ref = (out_ref or "").rstrip("\r\n")
        branch = (full_ref[len("refs/heads/"):]
                  if full_ref.startswith("refs/heads/") else "")
        if (rc_sha != 0 or rc_ref != 0 or not branch
                or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha)):
            raise RuntimeError(
                f"Could not read the branch of the {repo_owner}/{repo_name} checkout")
        url = (f"{self.api_base_url}/repositories/{indexed_repo_id}/git/ref/heads/"
               f"{quote(branch, safe='/')}")
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=30),
            ) as session:
                async with session.get(
                    url, headers={"Accept": "application/vnd.github.v3+json"},
                ) as response:
                    status = response.status
                    data = await response.json() if status == 200 else None
        except Exception as e:
            raise RuntimeError(
                f"Could not confirm the {repo_owner}/{repo_name} checkout's branch: {e}"
            ) from e
        obj = data.get("object") if isinstance(data, dict) else None
        head = obj.get("sha") if isinstance(obj, dict) else None
        if status == 200 and isinstance(head, str) and head.lower() == sha:
            return
        raise RuntimeError(
            f"The {branch} branch of indexed repository id {indexed_repo_id} is not at "
            f"the {repo_owner}/{repo_name} checkout's commit (HTTP {status}); the "
            "checkout is not kept"
        )

    async def _check_public_identity(
        self, repo_owner: str, repo_name: str, indexed_repo_id: int
    ) -> None:
        """Raise RepositoryIdentityError unless an anonymous GitHub lookup of
        owner/repo reports ``indexed_repo_id``: a renamed repository's name
        can be taken by another public one, and the anonymous clone is
        found by name (#132 review). A lookup that gives no answer raises
        RuntimeError (fail closed), as does one that takes longer than 30 s,
        so a stalled answer never holds the search-clone lock for aiohttp's
        five-minute default (#132 review)."""
        url = f"{self.api_base_url}/repos/{repo_owner}/{repo_name}"
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=30),
            ) as session:
                async with session.get(
                    url, headers={"Accept": "application/vnd.github.v3+json"},
                ) as response:
                    status = response.status
                    data = await response.json() if status == 200 else None
        except Exception as e:
            raise RuntimeError(
                f"Could not confirm that {repo_owner}/{repo_name} is still the indexed "
                f"repository: {e}"
            ) from e
        found = data.get("id") if isinstance(data, dict) else None
        if status == 200 and (
            not isinstance(found, int) or isinstance(found, bool) or found <= 0
        ):
            # A 200 without a positive numeric id names no repository: inconclusive,
            # so the search fails closed and can be retried, with no
            # rebuild advice (#132 review).
            raise RuntimeError(
                f"Could not confirm that {repo_owner}/{repo_name} is still the indexed "
                "repository (GitHub's answer carried no repository id)"
            )
        if status == 200 and found == indexed_repo_id:
            return
        if status == 200:
            # Only a 200 naming another id is a mismatch. A 404 is
            # inconclusive: the same repository may have gone private (or
            # been renamed away), which a rebuild cannot fix, so it fails
            # closed below without rebuild advice (#132 review).
            raise RepositoryIdentityError(
                f"{repo_owner}/{repo_name} on GitHub is repository id {found}, not the "
                f"indexed id {indexed_repo_id}"
            )
        raise RuntimeError(
            f"Could not confirm that {repo_owner}/{repo_name} is still the indexed "
            f"repository (GitHub answered HTTP {status})"
        )

    async def _verify_clone_origin(
        self, repo_path: Path, repo_owner: str, repo_name: str
    ) -> bool:
        """Check that an existing clone's origin remote matches owner/repo."""
        if not (repo_path / ".git").is_dir():
            return False
        from app.repo_knowledge import _run_git
        try:
            # The clone's own environment (no system or global config): a
            # host url.<base>.insteadOf rewrite would otherwise change the
            # reported URL, fail this check and re-clone on every search.
            # Bounded: _run_git kills and reaps a stalled git before this
            # returns, so the search-clone lock is never held by it
            # (#132 review).
            returncode, stdout, _stderr = await _run_git(
                ["-C", str(repo_path), "remote", "get-url", "origin"],
                timeout=30, anonymous=True,
            )
        except Exception as e:
            log.warning(f"Failed to read origin remote for {repo_path}: {e}")
            return False
        if returncode != 0:
            return False
        origin = (stdout or "").strip()
        expected = re.compile(
            rf"^https://(?:[^@/]+@)?github\.com/{re.escape(repo_owner)}/{re.escape(repo_name)}(?:\.git)?/?$",
            re.IGNORECASE,
        )
        return bool(expected.match(origin))

    async def _get_cached_results(self, cache_key: str) -> Optional[SearchResponse]:
        """Retrieve cached search results if available and not expired."""
        return await self.cache_manager.get_search_results(cache_key)

    async def _cache_results(self, cache_key: str, response: SearchResponse):
        """Cache search results under the key the read used."""
        await self.cache_manager.set_search_results(cache_key, response)

    def _get_search_cache_key(
        self,
        repo_owner: str,
        repo_name: str,
        query: str,
        file_pattern: str,
        search_type: str,
        max_results: int = 5,
        context_lines: int = 3,
        require_public: bool = False,
        expected_repo_id: Optional[int] = None,
        cache_binding: Optional[str] = None,
        indexed_repo_id: Optional[int] = None,
        backend: Optional[str] = None,
    ) -> str:
        """Cache key for one search: the repo prefix plus a sha256 (64 hex
        digits) of every parameter that shapes the results, including the
        access mode (public-only or credentialed, and the granted repository
        id), so results read one way are never served for the other
        (#132 review). ``cache_binding`` (the row's generation, see
        search_codebase) and ``indexed_repo_id`` (the id a local checkout is
        checked against) are part of it as well, each as its own field, and
        ``backend`` ("api" for a GitHub API result; None for a local one)."""
        import hashlib
        # JSON, so no value can run into the next (a ':' in the query).
        # The leading version retires every entry written before the result
        # identity check: one of those could hold another repository's
        # snippets, and the cache is read before that check runs. Bump it
        # whenever a change makes old cached results unsafe to serve.
        parts = json.dumps(
            [_SEARCH_CACHE_KEY_VERSION,
             f"{repo_owner}/{repo_name}", search_type, file_pattern,
             max_results, context_lines, query,
             bool(require_public), expected_repo_id]
            # Appended only when given, so an unbound key is unchanged.
            + ([cache_binding] if cache_binding is not None else [])
            + ([{"indexed_repo_id": indexed_repo_id}]
               if indexed_repo_id is not None else [])
            + ([{"backend": backend}] if backend is not None else []),
            ensure_ascii=False,
        )
        # Prefixed by repo so RepoCacheManager.invalidate_repo can find them (#128).
        return search_cache_prefix(repo_owner, repo_name) + hashlib.sha256(
            parts.encode("utf-8", errors="surrogatepass")).hexdigest()
