"""
Report Interview System - AI-guided multi-message report creation.

This module provides:
- Category-aware templates for structured report fields
- Missing field detection
- AI prompts for extraction and follow-up questions
- Draft-to-GitHub-issue formatting
"""
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from app.model_registry import resolve

log = logging.getLogger("report_interview")

# Words that steer an open interview ("done", "cancel", ...). Matched as whole
# words: as substrings they caught "abandoned", "undone", "previewed" (#115).
_INTERVIEW_CONTROL_RE = re.compile(
    r"\b(?:done|submit|cancel|abandon|preview|pause|file it|that'?s all|save for later)\b",
    re.IGNORECASE,
)

def has_control_word(content: str, *words: str) -> bool:
    """Whether ``content`` contains one of ``words`` as a whole word or phrase.

    Substring checks caught "uncancelled", "undone" and "previewed" (#115).
    """
    text = content or ""
    return any(
        re.search(r"\b" + re.escape(w) + r"\b", text, re.IGNORECASE) for w in words
    )


# A control word counts as a command only in a message about this long or
# shorter (#82): "ok I'm done, submit it please" is a command,
# "the submit button does nothing on Safari" is a detail for the draft.
INTERVIEW_COMMAND_MAX_LEN = 30


def is_interview_command(content: str, *words: str, max_len: int = INTERVIEW_COMMAND_MAX_LEN) -> bool:
    """Whether ``content`` is a short message that uses one of ``words``
    (see has_control_word): a command, not a sentence that mentions one."""
    # The bot's mention does not count toward the length: "@bot cancel" is
    # a command (PR 99 council, item 5).
    text = _MENTION_RE.sub(" ", content or "").strip()
    return len(text) <= max_len and has_control_word(text, *words)


# A Discord user or role mention, raw (<@123>, <@!123>, <@&123>).
_MENTION_RE = re.compile(r"<@[!&]?\d+>")


# An interview untouched this long no longer captures new messages.
INTERVIEW_CAPTURE_MAX_AGE = timedelta(hours=24)


def interview_should_capture(
    draft: dict,
    *,
    channel_id: int,
    content: str,
    mentioned: bool,
    now: datetime | None = None,
    posted_channel_id: int | None = None,
) -> bool:
    """Whether a message from a user with an active draft goes to the interview.

    Only messages in the draft's own channel or thread are captured, and only
    while the draft is recent: an old or far-away draft used to swallow every
    later @mention, so chat reports never reached the confirmation (#115).
    The user can still resume the draft from its channel.
    """
    places = {str(v) for v in (draft.get("channel_id"), draft.get("thread_id")) if v}
    # posted_channel_id: where the user actually posted, when thread-on-address
    # routed the mention into a new thread before this check ran. Only that
    # counts, not every thread under the draft's channel.
    here = {str(v) for v in (channel_id, posted_channel_id) if v}
    if places and not (places & here):
        return False
    updated = draft.get("updated_at")
    if updated:
        try:
            ts = datetime.fromisoformat(str(updated).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if (now or datetime.now(timezone.utc)) - ts > INTERVIEW_CAPTURE_MAX_AGE:
                return False
        except ValueError:
            pass  # unknown format: keep the old behaviour
    if mentioned:
        return True
    # Unmentioned chat is captured only when it is a short command, so "I
    # tried to cancel my order" is not added to a draft (PR 99 council,
    # item 6).
    text = _MENTION_RE.sub(" ", content or "").strip()
    return len(text) <= INTERVIEW_COMMAND_MAX_LEN and bool(_INTERVIEW_CONTROL_RE.search(text))


# Category-specific templates defining required and optional fields
# The categories a report can be given. "other" used to be one; its template
# below stays for an interview that has no category yet and for saved drafts.
REPORT_CATEGORIES: tuple[str, ...] = ("error", "suggestion")


def report_category(value: Any) -> str:
    """``value`` as a report category. Anything that is not one, including the
    retired "other", becomes "suggestion": general feedback is filed as one."""
    key = str(value or "").strip().lower()
    return key if key in REPORT_CATEGORIES else "suggestion"


def category_display_name(value: Any) -> str:
    """The name shown for the category a report is filed under."""
    return CATEGORY_TEMPLATES[report_category(value)]["display_name"]


CATEGORY_TEMPLATES: dict[str, dict[str, Any]] = {
    "error": {
        "display_name": "Bug Report",
        "emoji": "🐛",
        "fields": {
            "steps_to_reproduce": {
                "type": "list",
                "required": True,
                "prompt": "What steps reproduce this issue?",
                "description": "Step-by-step instructions to reproduce the bug",
            },
            "expected_behavior": {
                "type": "text",
                "required": True,
                "prompt": "What should happen instead?",
                "description": "What you expected to happen",
            },
            "actual_behavior": {
                "type": "text",
                "required": True,
                "prompt": "What actually happens?",
                "description": "What actually happens (the bug)",
            },
            "environment": {
                "type": "text",
                "required": False,
                "prompt": "What environment are you using? (browser, OS, version)",
                "description": "Browser, OS, app version, etc.",
            },
            "error_messages": {
                "type": "text",
                "required": False,
                "prompt": "Are there any error messages?",
                "description": "Exact error text if any",
            },
            "frequency": {
                "type": "choice",
                "required": False,
                "choices": ["Always", "Sometimes", "Once"],
                "prompt": "How often does this happen?",
                "description": "How reliably the bug occurs",
            },
        },
        "priority_order": [
            "steps_to_reproduce",
            "actual_behavior",
            "expected_behavior",
            "environment",
            "error_messages",
            "frequency",
        ],
    },
    "suggestion": {
        "display_name": "Feature Request",
        "emoji": "💡",
        "fields": {
            "user_story": {
                "type": "text",
                "required": False,
                "prompt": "Can you describe this as 'As a [user], I want [feature], so that [benefit]'?",
                "description": "User story format",
            },
            "use_case": {
                "type": "text",
                "required": True,
                "prompt": "What problem does this solve? When would you use it?",
                "description": "Concrete scenario where this feature helps",
            },
            "acceptance_criteria": {
                "type": "list",
                "required": False,
                "prompt": "How would you know this feature is complete?",
                "description": "Criteria for done",
            },
            "priority": {
                "type": "choice",
                "required": False,
                "choices": ["Nice to have", "Important", "Critical"],
                "prompt": "How important is this feature to you?",
                "description": "Relative priority",
            },
            "alternatives": {
                "type": "text",
                "required": False,
                "prompt": "Have you considered any workarounds or alternatives?",
                "description": "Other approaches considered",
            },
        },
        "priority_order": [
            "use_case",
            "user_story",
            "acceptance_criteria",
            "priority",
            "alternatives",
        ],
    },
    "other": {
        "display_name": "General Report",
        "emoji": "📝",
        "fields": {
            "context": {
                "type": "text",
                "required": False,
                "prompt": "Can you provide any background context?",
                "description": "Background information",
            },
        },
        "priority_order": ["context"],
    },
}


def get_missing_fields(draft: dict) -> list[str]:
    """
    Determine which fields are still missing from a draft.

    Args:
        draft: Draft dictionary with category, title, description, fields

    Returns:
        List of field names that are missing or empty
    """
    missing = []
    category = draft.get("category") or "other"
    template = CATEGORY_TEMPLATES.get(category, CATEGORY_TEMPLATES["other"])

    # Check core fields
    if not draft.get("title"):
        missing.append("title")
    if not draft.get("description"):
        missing.append("description")

    # Check category-specific fields
    fields = draft.get("fields", {})
    for field_name, field_config in template["fields"].items():
        value = fields.get(field_name)
        if value is None or value == "" or value == []:
            # Only add required fields
            if field_config.get("required", False):
                missing.append(field_name)

    return missing


def get_next_prompt(draft: dict) -> str | None:
    """
    Get the next question to ask based on missing fields.

    Args:
        draft: Current draft state

    Returns:
        Prompt string or None if all required fields are filled
    """
    category = draft.get("category") or "other"
    template = CATEGORY_TEMPLATES.get(category, CATEGORY_TEMPLATES["other"])
    fields = draft.get("fields", {})

    # Check core fields first
    if not draft.get("title"):
        return "What's a short title for this report?"
    if not draft.get("description"):
        return "Can you describe the issue in more detail?"

    # Follow priority order for category-specific fields
    for field_name in template.get("priority_order", []):
        field_config = template["fields"].get(field_name, {})
        value = fields.get(field_name)
        if (value is None or value == "" or value == []) and field_config.get("required"):
            return field_config.get("prompt", f"Please provide {field_name}")

    return None  # All required fields filled


def format_draft_preview(draft: dict, project_name: str | None = None) -> str:
    """
    Format a draft as a preview string for display.

    Args:
        draft: Draft dictionary
        project_name: Optional project name override

    Returns:
        Formatted preview string
    """
    category = draft.get("category") or "other"
    template = CATEGORY_TEMPLATES.get(category, CATEGORY_TEMPLATES["other"])
    emoji = template.get("emoji", "📋")
    # The label is the category the report is filed under: a draft with no
    # category, or the retired "other", is filed as a suggestion.
    cat_name = category_display_name(category)

    project = project_name or draft.get("project", "Unknown")
    title = draft.get("title", "(no title)")
    description = draft.get("description", "")
    fields = draft.get("fields", {})
    attachments = draft.get("attachments", [])

    lines = [
        f"**{emoji} Report Preview for {project}**",
        "",
        f"**Title:** {title}",
        f"**Category:** {cat_name}",
    ]

    if description:
        lines.append(f"\n**Description:**\n{description[:500]}{'...' if len(description) > 500 else ''}")

    # Add category-specific fields
    for field_name in template.get("priority_order", []):
        value = fields.get(field_name)
        if value:
            field_config = template["fields"].get(field_name, {})
            display_name = field_config.get("description", field_name.replace("_", " ").title())
            if isinstance(value, list):
                value_str = "\n".join(f"  {i+1}. {v}" for i, v in enumerate(value))
                lines.append(f"\n**{display_name}:**\n{value_str}")
            else:
                lines.append(f"\n**{display_name}:** {value}")

    if attachments:
        att_list = "\n".join(f"  • {a['filename']}" for a in attachments[:5])
        if len(attachments) > 5:
            att_list += f"\n  ... and {len(attachments) - 5} more"
        lines.append(f"\n**📎 Attachments:**\n{att_list}")

    return "\n".join(lines)


def format_draft_for_github(draft: dict, reporter_name: str, reporter_full: str) -> str:
    """
    Format a draft as GitHub issue body markdown.

    Args:
        draft: Draft dictionary
        reporter_name: Display name of reporter
        reporter_full: Full username of reporter

    Returns:
        GitHub issue body markdown
    """
    category = draft.get("category") or "other"
    template = CATEGORY_TEMPLATES.get(category, CATEGORY_TEMPLATES["other"])

    description = draft.get("description", "")
    fields = draft.get("fields", {})
    attachments = draft.get("attachments", [])
    contributors = draft.get("contributors", [])

    lines = [
        f"**Reported by:** {reporter_name} (`{reporter_full}`)",
        "",
    ]

    if description:
        lines.append(description)
        lines.append("")

    # Add structured fields with headers
    for field_name in template.get("priority_order", []):
        value = fields.get(field_name)
        if value:
            field_config = template["fields"].get(field_name, {})
            display_name = field_config.get("description", field_name.replace("_", " ").title())
            lines.append(f"### {display_name}")
            if isinstance(value, list):
                for i, v in enumerate(value):
                    lines.append(f"{i+1}. {v}")
            else:
                lines.append(value)
            lines.append("")

    # Add contributors section for thread conversions
    if contributors:
        lines.append("### Discussion Participants")
        for c in contributors:
            lines.append(f"- @{c['display_name']}: {c.get('contribution_summary', 'Participated')}")
        lines.append("")

    # Add attachments
    if attachments:
        lines.append("### Attachments")
        for att in attachments:
            lines.append(f"![{att['filename']}]({att['url']})")
            if att.get("s3_uri"):
                lines.append(f"Stored at: `{att['s3_uri']}`")
        lines.append("")

    return "\n".join(lines)


# System prompt for AI extraction
EXTRACTION_SYSTEM_PROMPT = """You are helping extract structured information from a user's message about a software issue or feature request.

Given the user's message and the current draft state, extract any new information and return it as JSON.

Current draft state:
{draft_state}

Category: {category}
Fields to look for: {fields_to_extract}

Return a JSON object with any fields you can extract from the user's message. Only include fields where you found clear information. Use these exact field names:
- title: A short title for the report (if they provide one)
- description: Main description text
- steps_to_reproduce: List of steps (for bugs)
- expected_behavior: What should happen (for bugs)
- actual_behavior: What actually happens (for bugs)
- environment: Browser, OS, version info
- error_messages: Any error text
- frequency: How often it happens
- user_story: "As a X, I want Y, so that Z" format (for features)
- use_case: Problem being solved (for features)
- acceptance_criteria: List of criteria (for features)
- priority: Importance level
- alternatives: Other approaches considered

If the user is asking a question or making conversation (not providing report info), return an empty object {{}}.

IMPORTANT: Return ONLY valid JSON, no markdown or explanation."""


FOLLOW_UP_SYSTEM_PROMPT = """You are a helpful assistant guiding a user through creating a detailed software report.

Current draft state:
{draft_state}

The user is creating a {category} report for {project}.

Missing information: {missing_fields}

Your job:
1. Acknowledge what the user just told you (briefly)
2. Ask about ONE missing piece of information from the list
3. Keep it conversational and friendly
4. If they seem done or frustrated, offer to submit what you have

Keep your response under 100 words."""


async def extract_from_message(
    message_content: str,
    draft: dict,
    llm_client,  # LLMClient instance
) -> dict:
    """
    Use LLM to extract structured information from user message.

    Args:
        message_content: User's message text
        draft: Current draft state
        llm_client: LLM client for API calls

    Returns:
        Dictionary of extracted fields
    """
    category = draft.get("category") or "other"
    template = CATEGORY_TEMPLATES.get(category, CATEGORY_TEMPLATES["other"])

    # Build list of fields to look for
    fields_list = list(template["fields"].keys())

    prompt = EXTRACTION_SYSTEM_PROMPT.format(
        draft_state=json.dumps({
            "title": draft.get("title"),
            "description": draft.get("description"),
            "fields": draft.get("fields", {}),
        }, indent=2),
        category=category,
        fields_to_extract=", ".join(fields_list),
    )

    try:
        # Use a fast model for extraction
        response = await llm_client.chat_simple(
            system_prompt=prompt,
            user_message=f"User message: {message_content}",
            model=resolve("openai", "gpt-mini"),  # Current cheap mini for extraction
            max_tokens=500,
        )

        # Parse JSON response
        # Handle potential markdown code blocks
        text = response.strip()
        if text.startswith("```"):
            text = text.split("```")[1]
            if text.startswith("json"):
                text = text[4:]
        text = text.strip()

        extracted = json.loads(text)
        return extracted if isinstance(extracted, dict) else {}

    except Exception as e:
        log.warning(f"Extraction failed: {e}")
        return {}


async def generate_follow_up(
    draft: dict,
    project_name: str | None,
    llm_client,
    command_note: str | None = None,
) -> str:
    """
    Generate a conversational follow-up message.

    Args:
        draft: Current draft state
        project_name: Project name for context
        llm_client: LLM client for API calls
        command_note: Extra system text on which commands may be named,
            where the server keeps some from the member (PR 128)

    Returns:
        Follow-up message string
    """
    category = draft.get("category") or "other"
    missing = get_missing_fields(draft)

    if not missing:
        return "I think we have everything! Ready to preview and submit? Just say \"done\" or \"submit\"."

    prompt = FOLLOW_UP_SYSTEM_PROMPT.format(
        draft_state=json.dumps({
            "title": draft.get("title"),
            "description": draft.get("description"),
            "fields": draft.get("fields", {}),
        }, indent=2),
        category=CATEGORY_TEMPLATES.get(category, {}).get("display_name", category),
        project=project_name or "the project",
        missing_fields=", ".join(missing),
    )
    if command_note:
        prompt += "\n\n" + command_note

    try:
        response = await llm_client.chat_simple(
            system_prompt=prompt,
            user_message="Generate a follow-up question.",
            model=resolve("openai", "gpt-mini"),
            max_tokens=150,
        )
        return response.strip()
    except Exception as e:
        log.warning(f"Follow-up generation failed: {e}")
        # Fallback to template-based prompt
        return get_next_prompt(draft) or "Anything else to add?"


# System prompt for thread synthesis
THREAD_SYNTHESIS_PROMPT = """You are analyzing a Discord thread discussion to create a structured report.

Thread messages (oldest to newest):
{messages}

Analyze this discussion and extract:
1. The core issue or feature being discussed
2. Key details, steps to reproduce, or requirements mentioned
3. Who contributed what information

Return a JSON object with:
{{
  "title": "Short title summarizing the issue/request",
  "description": "Synthesized description of what's being discussed",
  "category": "error" or "suggestion",
  "fields": {{
    // Relevant structured fields based on category
  }},
  "contributors": [
    {{"user_id": "123", "display_name": "Alice", "contribution_summary": "Reported the issue"}},
    ...
  ]
}}

Return ONLY valid JSON."""


async def synthesize_thread(
    messages: list[dict],  # List of {author_id, author_name, content, timestamp}
    llm_client,
) -> dict:
    """
    Synthesize a thread discussion into a structured draft.

    Args:
        messages: List of message dicts from thread
        llm_client: LLM client

    Returns:
        Draft-like dictionary with extracted information
    """
    # Format messages for prompt
    formatted = []
    for m in messages[:100]:  # Limit to 100 messages
        formatted.append(f"[{m['author_name']}]: {m['content'][:500]}")

    messages_text = "\n".join(formatted)

    prompt = THREAD_SYNTHESIS_PROMPT.format(messages=messages_text)

    try:
        response = await llm_client.chat_simple(
            system_prompt=prompt,
            user_message="Synthesize this thread.",
            model=resolve("openai", "gpt"),  # Use better model for synthesis
            max_tokens=1000,
        )

        # Parse JSON
        text = response.strip()
        if text.startswith("```"):
            text = text.split("```")[1]
            if text.startswith("json"):
                text = text[4:]
        text = text.strip()

        return json.loads(text)

    except Exception as e:
        log.error(f"Thread synthesis failed: {e}")
        return {
            "title": "Thread Discussion",
            "description": "Failed to synthesize thread",
            "category": "suggestion",
            "fields": {},
            "contributors": [],
        }
