"""Intelligent conversation context management."""
from typing import List, Dict
import re


def compress_conversation_context(messages: List[Dict[str, str]], max_messages: int = 10) -> List[Dict[str, str]]:
    """Compress conversation history intelligently to reduce token usage.

    Strategy:
    1. Always keep the most recent messages (last 3-5)
    2. Summarize or skip middle messages if history is long
    3. Keep system messages and important context

    Args:
        messages: List of message dicts with 'role' and 'content'
        max_messages: Maximum number of messages to keep

    Returns:
        Compressed list of messages
    """
    if len(messages) <= max_messages:
        return messages

    # Separate system messages from user/assistant messages
    system_msgs = [m for m in messages if m.get("role") == "system"]
    conversation_msgs = [m for m in messages if m.get("role") in ("user", "assistant")]

    if len(conversation_msgs) <= max_messages:
        # No need to compress if we're within limits
        return messages

    # Strategy: Keep first 2 and last (max_messages - 4), summarize middle
    keep_first = 2
    keep_last = max_messages - 4

    if keep_last < 3:
        keep_last = 3
        keep_first = 1

    first_msgs = conversation_msgs[:keep_first]
    last_msgs = conversation_msgs[-keep_last:]
    middle_msgs = conversation_msgs[keep_first:-keep_last]

    # Create a summary of middle messages
    if middle_msgs:
        user_count = sum(1 for m in middle_msgs if m.get("role") == "user")
        assistant_count = sum(1 for m in middle_msgs if m.get("role") == "assistant")

        summary = {
            "role": "system",
            "content": f"[{len(middle_msgs)} messages omitted: {user_count} user messages, {assistant_count} assistant responses]"
        }
        compressed = system_msgs + first_msgs + [summary] + last_msgs
    else:
        compressed = system_msgs + first_msgs + last_msgs

    return compressed


def should_include_full_history(content: str) -> bool:
    """Determine if a message requires full conversation history.

    Args:
        content: User message content

    Returns:
        True if full history should be sent
    """
    # Keywords that suggest the user is referring to previous conversation
    context_keywords = [
        "you said", "you mentioned", "you told me",
        "we discussed", "we talked about", "our conversation",
        "earlier", "before", "previously", "last time",
        "remember when", "as you said",
    ]

    lower_content = content.lower()
    return any(keyword in lower_content for keyword in context_keywords)


def estimate_token_count(messages: List[Dict[str, str]]) -> int:
    """Rough estimate of token count for a list of messages.

    Uses simple heuristic: 1 token ~= 4 characters

    Args:
        messages: List of message dicts

    Returns:
        Estimated token count
    """
    total_chars = sum(len(m.get("content", "")) for m in messages)
    return total_chars // 4


def smart_truncate_message(content: str, max_chars: int = 500) -> str:
    """Intelligently truncate long messages while preserving meaning.

    Tries to:
    1. Keep complete sentences
    2. Preserve important content (questions, commands)
    3. Add clear truncation indicator

    Args:
        content: Message content
        max_chars: Maximum character limit

    Returns:
        Truncated content
    """
    if len(content) <= max_chars:
        return content

    # Try to truncate at sentence boundary
    truncated = content[:max_chars]
    last_period = truncated.rfind('.')
    last_question = truncated.rfind('?')
    last_exclamation = truncated.rfind('!')

    # Find the last sentence boundary
    last_boundary = max(last_period, last_question, last_exclamation)

    if last_boundary > max_chars // 2:
        # Good boundary found - use it
        truncated = content[:last_boundary + 1]
    else:
        # No good boundary - truncate at word
        last_space = truncated.rfind(' ')
        if last_space > max_chars // 2:
            truncated = content[:last_space]

    return truncated + "... [truncated]"
