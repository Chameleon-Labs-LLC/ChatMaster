"""
Message intent detection for invite and hush functionality.

Provides helper functions to detect when users are asking about Discord invites
or want the bot to be quiet, with LLM-based context analysis for ambiguous cases.
"""
import logging
import re
from typing import NamedTuple, Optional

import discord

from app.llm_classifier import LLMClassifier

log = logging.getLogger("message_intent")


# Keywords that suggest invite intent
INVITE_KEYWORDS = [
    r"\binvit(e|ing|ation)\b",
    r"\bjoin\b",
    r"\blink\b.*\bserver\b",
    r"\bserver\b.*\blink\b",
    r"\bhow.*\bget\s+in\b",
    r"\badd.*\bpeople\b",
]

# Keywords that suggest hush intent
HUSH_KEYWORDS = [
    r"\bhush\b",
    r"\bquiet\b",
    r"\bsilence\b",
    r"\bshut\s+up\b",
    r"\bstop\s+talking\b",
    r"\bstop\s+responding\b",
    r"\bstop\s+replying\b",
    r"\bleave\s+me\s+alone\b",
    r"\bgo\s+away\b",
    r"\bstop\s+it\b",
    r"\bsh{2,}\b",           # "shh", "shhh", "shhhh", etc.
    r"\bs{2,}h{2,}\b",       # "sshh", "ssshh", etc. (not "ssh" which means Secure Shell)
    r"\bshush\b",            # "shush"
    r"\bbe\s+quiet\b",       # "be quiet"
    r"\bstfu\b",             # common internet slang
    r"\bzip\s+it\b",         # "zip it"
    r"\bknock\s+it\s+off\b", # "knock it off"
]

# Patterns that indicate a NEW report request (should use isolated context)
# These patterns indicate the user is starting a new report, not continuing one
# Optional conversational lead-in before a report request, so "can you file a
# bug for CM" and "please create a report" start report mode like "file a bug".
_REPORT_LEAD_IN = (
    r"^(?:(?:hey|hi|ok|okay|so|please|pls|can\s+you|could\s+you|would\s+you|"
    r"will\s+you|i\s+want\s+to|i'?d\s+like\s+to|i\s+need\s+to|let'?s)[\s,]+)*"
)
# "don't interview me for a bug report" is not a request. Fixed-width
# lookbehinds, one per negation.
_NOT_NEGATED = r"(?<!n't\s)(?<!not\s)(?<!never\s)(?<!stop\s)"

REPORT_START_PATTERNS = [
    _REPORT_LEAD_IN + r"(error|bug|issue)\s+(for|in|with)\s+\w+",  # "error for CM", "bug in ImageAI"
    _REPORT_LEAD_IN + r"(suggest|suggestion|feature)\s+(for|in)\s+\w+",  # "suggest for CL"
    _REPORT_LEAD_IN + r"(report|enhancement)\s+(for|in)\s+\w+",  # "report for ChatMaster"
    _REPORT_LEAD_IN + r"new\s+(error|bug|issue|report|suggestion)\s+(for|in)\s+\w+",  # "new error for CM"
    _REPORT_LEAD_IN + r"(create|file|submit|open|make|report)\s+(a\s+|an\s+)?(new\s+)?(report|bug|issue|suggestion)\b",  # "file a bug", "report a bug"
    # "help me write up a bug report", "draft a feature request": named
    # software report kinds only, so "write a report" (school) does not count.
    _REPORT_LEAD_IN + r"(?:help\s+me\s+)?(?:write|draft|put\s+together|start|create|file|submit|open|make)"
    r"\s+(?:up\s+)?(?:a\s+|an\s+)?(?:new\s+)?(?:bug\s+report|feature\s+request|github\s+issue)\b",
    # "interview me for a bug report", "for this report, interview me": the
    # report is gathered over several turns, which must all be report turns.
    # A connecting "for/about a ..." and named report kinds only, so
    # "interview me about the issue with my landlord" does not count.
    _NOT_NEGATED + r"\binterview\s+me\b[^\n]{0,40}?\b(?:for|about|on)\s+(?:a|an)\s+(?:new\s+)?"
    r"(?:bug\s+report|report(?!\s+(?:card|on)\b)|bug|feature\s+(?:request|suggestion)|suggestion)\b",
    r"\b(?:file|write|make|create|submit|start)\s+(?:a|an)\s+(?:new\s+)?"
    r"(?:bug\s+report|report(?!\s+(?:card|on)\b)|feature\s+request|suggestion)\b[^\n]{0,60}?" + _NOT_NEGATED + r"\binterview\s+me\b",
    r"\bfor\s+(?:this|my|a|an|the)\s+(?:new\s+)?"
    r"(?:bug\s+report|report(?!\s+(?:card|on)\b)|feature\s+(?:request|suggestion)|suggestion)\s*[,:;\-]?\s*(?:please\s+)?" + _NOT_NEGATED + r"interview\s+me\b",
]


def _named_project_words(text: str) -> list[str]:
    """Words a report request may use to name its project: "bug for IAI",
    "issue in CM", and "report ChatMaster bug" / "report - QS - ..." (#15)."""
    # A leading "report CM ..." names the project outright, so it goes first:
    # in "report CM bug with ImageAI integration" the project is CM. Only a
    # leading command counts: in "bug for CM: the report ImageAI generates is
    # empty" the project is still CM.
    words = re.findall(_REPORT_LEAD_IN + r"report\s*[-:]?\s*(?:the\s+)?(\w+)", text)
    words += re.findall(r"\b(?:for|in|with)\s+(\w+)", text)
    return words


def report_request_project(content: str) -> str | None:
    """The known project a report request names ("bug for IAI" -> imageai)."""
    for w in _named_project_words(content.strip().lower()):
        if w in PROJECT_ALIASES:
            return PROJECT_ALIASES[w]
    return None


def starts_new_report(content: str, active_start: str | None) -> bool:
    """Whether a report request during an active report starts a new one.

    New: the user says so ("a new report", "another bug"), or names a project
    other than the active report's. Otherwise ("please file it", "create a
    report for CM" during a CM report) it submits the active report.
    """
    text = content.strip().lower()
    if re.search(r"\b(?:new|another|different|separate|second)\s+(?:report|bug|issue|error|suggestion)\b", text):
        return True
    named = report_request_project(text)
    if named is None:
        return False
    return named != (report_request_project(active_start or "") or named)


class ReportTurnDecision(NamedTuple):
    """What a chat turn does about report mode (#112, ops #181 item 4)."""
    leave_report: bool  # end the refused report this author started, first
    begin_report: bool  # start a report: this turn becomes its first turn
    replaces_report: bool  # the report begun replaces an active one
    in_report: bool  # the session's report mode after this turn's decision
    is_report_context: bool  # the turn is handled as a report turn
    report_refused_turn: bool  # the model is told no report was filed


def decide_report_turn(*, in_report: bool, starter_id: int | None, author_id: int,
                       requested: bool, blocked: str | None,
                       starts_new: bool) -> ReportTurnDecision:
    """The start-of-turn report decision, without side effects.

    ``requested``: the message asks for a report. ``blocked``: why chat may
    not file one for this author here ("limited", "unknown"), or None.
    ``starts_new``: during an active report, this request starts a new one
    rather than submitting it (``starts_new_report``; True when the active
    report has no start marker).
    """
    refused = bool(blocked and (requested or in_report))
    leave = bool(blocked and in_report and starter_id == author_id)
    if leave:
        in_report = False
    context = requested
    if blocked and not in_report:
        # No report can be filed on this turn, so it is ordinary chat, not a
        # report turn missing its isolation marker.
        context = False
    begin = replaces = False
    if context and not blocked:
        continues = in_report and not starts_new
        replaces = in_report and not continues
        begin = not continues
        in_report = True
    return ReportTurnDecision(
        leave_report=leave, begin_report=begin, replaces_report=replaces,
        in_report=in_report, is_report_context=bool(context or in_report),
        report_refused_turn=refused,
    )


def report_request_names_project(content: str) -> bool:
    """True when a report request names its project ("bug for IAI").

    Used to tell a new report apart from "please file it" while a report is
    already in progress.
    """
    words = _named_project_words(content.strip().lower())
    # Only known project names and aliases count, so "for me", "in the
    # thread" or "with the details above" keep the active report.
    return any(w in PROJECT_ALIASES for w in words)


# A refusal: a negation, then "interview me" either right after it (any
# punctuation between, "don't. interview me") or within a few words of the
# same sentence ("don't, for any reason at all, interview me"). The words may
# not cross a sentence end, so "There is no workaround. Interview me for a
# bug report" still starts report mode.
_REFUSED_INTERVIEW_RE = re.compile(
    r"\b(?:don'?t|dont|do\s+not|never|not|no|stop|without)\b"
    r"(?:[\s,.;:!?\-]+|(?:[\s,;:\-]+[\w']+){1,6}?[\s,;:\-]+)interview\s+me\b"
)


def detect_new_report_request(content: str) -> bool:
    """
    Detect if the message content indicates a NEW report request.

    This is used for report context isolation - when a user starts a new report,
    we should not include previous report conversation history to prevent mixing
    up multiple report requests.

    Args:
        content: Message content (without bot mention)

    Returns:
        True if this looks like a new report request that needs isolated context
    """
    # Clean the content: trim, fold runs of spaces and tabs to one space and
    # use a plain apostrophe, so the one-space negation lookbehinds in
    # _NOT_NEGATED see "don't  interview me" and "don’t interview me" too.
    text = re.sub(r"[^\S\n]+", " ", content.strip().lower()).replace("\u2019", "'")
    # A refused interview ("please don't interview me", "dont ever interview
    # me", "do not, ever, interview me") is taken out before matching: a
    # negation within the three words before "interview me".
    text = _REFUSED_INTERVIEW_RE.sub(" refused ", text)

    # Check against report start patterns
    for pattern in REPORT_START_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            log.debug(f"Detected new report request: pattern '{pattern}' matched '{text[:50]}'")
            return True

    return False


# Project name aliases for quick report detection
PROJECT_ALIASES = {
    "cm": "chatmaster",
    "chatmaster": "chatmaster",
    "iai": "imageai",
    "imageai": "imageai",
    "qs": "quickstock",
    "quickstock": "quickstock",
    "hc": "healthcheck",
    "healthcheck": "healthcheck",
    "rs": "realtyshield",
    "realtyshield": "realtyshield",
    "cl": "chameleonlabs",
    "chameleonlabs": "chameleonlabs",
}

# "report ChatMaster bug at 00:19" (#15) and "report - QS - suggestion - ..."
# (#50): "report" followed by a known project. Limited to project names, so
# "report this user" or "report card" do not start report mode.
REPORT_START_PATTERNS.append(
    _REPORT_LEAD_IN
    + r"report\s*[-:]?\s*(?:the\s+)?(?:"
    + "|".join(sorted(map(re.escape, PROJECT_ALIASES), key=len, reverse=True))
    + r")\b"
)

NON_SOFTWARE_REPORT_PATTERNS = [
    r"\bschool\s+report\b",
    r"\bbook\s+report\b",
    r"\bresearch\s+paper\b",
    r"\bterm\s+paper\b",
    r"\bessay\b",
    r"\bhomework\b",
    r"\bclass\s+assignment\b",
    r"\blab\s+report\b",
    r"\bhistory\s+report\b",
    r"\benglish\s+report\b",
    r"\bscience\s+report\b",
]

SOFTWARE_REPORT_KEYWORDS = {
    "bug", "error", "issue", "crash", "broken", "fails", "failing", "feature",
    "suggestion", "repo", "repository", "code", "app", "website", "ui", "ux",
    "login", "server", "deploy", "deployment", "database", "api", "endpoint",
    "frontend", "backend", "thread", "stack", "trace", "config", "settings",
    "version", "build", "release", "screen", "screenshot", "workflow",
}


def classify_report_topic(
    content: str,
    *,
    project: str | None = None,
    category: str | None = None,
) -> tuple[str, str]:
    """Classify whether a report message is about software/product work.

    Returns:
        (relevance, reason) where relevance is one of:
        - "software"
        - "non_software"
        - "uncertain"
    """
    text = (content or "").strip().lower()
    if not text:
        return "uncertain", "No user message content to classify yet."

    project_hint = (project or "").strip().lower()
    category_hint = (category or "").strip().lower()

    for pattern in NON_SOFTWARE_REPORT_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            if not project_hint and category_hint not in {"error", "suggestion"}:
                return "non_software", f"Matched non-software pattern: {pattern}"

    software_hits = sorted({kw for kw in SOFTWARE_REPORT_KEYWORDS if kw in text})

    if project_hint:
        project_normalized = PROJECT_ALIASES.get(project_hint, project_hint)
        if project_normalized:
            return "software", f"Project selected: {project}"

    if category_hint in {"error", "suggestion"} and software_hits:
        return "software", f"Category '{category}' with software keywords: {', '.join(software_hits[:5])}"

    if len(software_hits) >= 2:
        return "software", f"Matched software keywords: {', '.join(software_hits[:5])}"

    if category_hint in {"error", "suggestion"}:
        return "uncertain", f"Category '{category}' suggests software, but message details are limited."

    return "uncertain", "Not enough evidence to confirm a software/product report."


def detect_complete_report(content: str) -> dict | None:
    """
    Detect if message contains a complete report with all required info.

    This enables "quick reports" where users can submit in a single message
    without going through the confirmation dialog.

    Patterns detected:
    - "error for CM. Title here. Details here."
    - "quick error for ImageAI title: My title desc: My description"
    - "suggest for ChatMaster. Add dark mode. Would help nighttime users."
    - "bug in CM: Login fails. When I click login it shows error."

    Args:
        content: Message content (without bot mention)

    Returns:
        Dict with {project, category, title, details} if complete, else None
    """
    text = content.strip()
    text_lower = text.lower()

    # Check for "quick" keyword which indicates user wants to skip confirmation
    is_quick = "quick" in text_lower

    # Detect category
    category = None
    if any(kw in text_lower for kw in ["error", "bug", "issue", "crash", "broken", "fails", "failing"]):
        category = "error"
    elif any(kw in text_lower for kw in ["suggest", "suggestion", "feature", "enhancement", "would be nice", "could you add"]):
        category = "suggestion"

    if not category:
        return None

    # Detect project using patterns like "for CM", "in ImageAI", "for chatmaster"
    project = None
    project_patterns = [
        r"(?:for|in|with)\s+(\w+)",  # "for CM", "in ImageAI"
        r"^(\w+)\s+(?:error|bug|issue|suggest)",  # "CM error", "ImageAI bug"
    ]

    for pattern in project_patterns:
        match = re.search(pattern, text_lower)
        if match:
            potential_project = match.group(1).lower()
            if potential_project in PROJECT_ALIASES:
                project = PROJECT_ALIASES[potential_project]
                break

    if not project:
        return None

    # Extract title and details
    title = None
    details = None

    # Check for explicit keywords first: title: and desc:/description:
    title_match = re.search(r"title:\s*(.+?)(?:(?:desc(?:ription)?:|$))", text, re.IGNORECASE)
    desc_match = re.search(r"desc(?:ription)?:\s*(.+?)$", text, re.IGNORECASE | re.DOTALL)

    if title_match:
        title = title_match.group(1).strip().rstrip(".")
    if desc_match:
        details = desc_match.group(1).strip()

    # If no explicit keywords, try to parse sentence structure
    # Pattern: "[trigger phrase]. [Title sentence]. [Details sentences]."
    if not title:
        # Remove the trigger phrase (e.g., "error for CM")
        trigger_patterns = [
            r"^(?:quick\s+)?(?:error|bug|issue|suggest(?:ion)?|feature|report)\s+(?:for|in|with)\s+\w+[.:]?\s*",
            r"^\w+\s+(?:error|bug|issue)[.:]?\s*",
        ]
        remaining = text
        for pattern in trigger_patterns:
            remaining = re.sub(pattern, "", remaining, flags=re.IGNORECASE).strip()

        if remaining:
            # Split by sentence boundaries (. or newline)
            sentences = re.split(r"[.\n]+", remaining)
            sentences = [s.strip() for s in sentences if s.strip()]

            if sentences:
                # First meaningful sentence is the title
                title = sentences[0][:200]  # Limit title length
                # Rest are details
                if len(sentences) > 1:
                    details = ". ".join(sentences[1:])

    # Validate we have minimum required info
    if not title or len(title) < 5:
        return None

    # If no details, use title as both (common for short reports)
    if not details:
        details = title

    result = {
        "project": project,
        "category": category,
        "title": title,
        "details": details,
        "is_quick": is_quick,
    }

    log.debug(f"Detected complete report: {result}")
    return result


def _check_keywords(text: str, patterns: list[str]) -> bool:
    """Check if text matches any of the keyword patterns (case-insensitive)."""
    text_lower = text.lower()
    for pattern in patterns:
        if re.search(pattern, text_lower):
            return True
    return False


def _get_recent_context(message: discord.Message, history_limit: int = 5) -> str:
    """
    Build context string from recent message history.
    Note: This requires message history to be available. For optimization,
    caller should provide cached history if possible.
    """
    # This is a placeholder - actual implementation needs to fetch history
    # For now, just return the current message
    return f"User message: {message.content}"


async def detect_invite_intent(
    message: discord.Message,
    classifier: Optional[LLMClassifier] = None,
    recent_messages: Optional[list[discord.Message]] = None,
) -> bool:
    """
    Detect if user is asking about Discord server invites.

    Args:
        message: The Discord message to analyze
        classifier: Optional LLM classifier for ambiguous cases
        recent_messages: Optional list of recent messages for context

    Returns:
        True if user appears to be asking about invites
    """
    content = message.content

    # Check for obvious invite keywords
    if _check_keywords(content, INVITE_KEYWORDS):
        log.debug("Invite intent detected via keywords in message %s", message.id)
        return True

    # If no classifier, can't do deeper analysis
    if not classifier:
        return False

    # Build context from recent messages
    context_parts = []
    if recent_messages:
        for msg in recent_messages[-5:]:  # Last 5 messages
            author = msg.author.display_name
            context_parts.append(f"{author}: {msg.content[:100]}")  # Limit length
    else:
        context_parts.append(f"{message.author.display_name}: {content}")

    context = "\n".join(context_parts)

    # Ask LLM classifier
    try:
        result = await classifier.classify(
            question="Is the user asking about joining the Discord server or requesting an invite link?",
            context=context,
        )
        log.debug("Invite intent classification for message %s: %s", message.id, result)
        return result == "YES"
    except Exception as e:
        log.error("Failed to classify invite intent: %s", e, exc_info=True)
        return False


async def detect_hush_intent(
    message: discord.Message,
    classifier: Optional[LLMClassifier] = None,
) -> bool:
    """
    Detect if user wants the bot to be quiet/hushed.

    Args:
        message: The Discord message to analyze
        classifier: Optional LLM classifier for ambiguous cases

    Returns:
        True if user wants bot to hush
    """
    content = message.content

    # Check for obvious hush keywords
    if _check_keywords(content, HUSH_KEYWORDS):
        log.debug("Hush intent detected via keywords in message %s", message.id)
        return True

    # If no classifier, can't do deeper analysis
    if not classifier:
        return False

    # Ask LLM classifier for ambiguous cases
    try:
        result = await classifier.classify(
            question="Does the user want the bot to stop responding or be quiet?",
            context=f"User message: {content}",
        )
        log.debug("Hush intent classification for message %s: %s", message.id, result)

        # If MAYBE, we should probably ask the user
        if result == "MAYBE":
            return False  # Don't auto-hush on ambiguous

        return result == "YES"
    except Exception as e:
        log.error("Failed to classify hush intent: %s", e, exc_info=True)
        return False


# Patterns suggesting user might benefit from interview mode
INTERVIEW_OFFER_PATTERNS = [
    r"i\s+found\s+a?\s*bug\s+but",
    r"something'?s?\s+broken",
    r"not\s+sure\s+how\s+to\s+(explain|describe)",
    r"it'?s?\s+complicated",
    r"let\s+me\s+try\s+to\s+(explain|describe)",
    r"hard\s+to\s+(explain|describe)",
    r"i\s+have\s+(an?\s+)?idea\s+but",
    r"where\s+do\s+i\s+start",
    r"how\s+do\s+i\s+report",
    r"can\s+you\s+help\s+me\s+(report|describe|explain)",
    r"i\s+don'?t\s+know\s+where\s+to\s+(begin|start)",
]


def detect_interview_offer_opportunity(content: str) -> bool:
    """
    Detect if user's message suggests they might benefit from interview mode.

    Interview mode helps users who have complex issues or don't know how to
    articulate their report clearly. This function detects uncertainty or
    complexity in their message.

    Args:
        content: Message content

    Returns:
        True if interview mode should be offered
    """
    text = content.lower().strip()

    for pattern in INTERVIEW_OFFER_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            log.debug(f"Interview offer opportunity detected: pattern '{pattern}'")
            return True

    return False