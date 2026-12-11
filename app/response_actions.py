"""LLM response-action protocol: react-with-emoji or stay silent.

Gives the chat LLM an explicit alternative to replying with text. The
system prompt (RESPONSE_ACTION_GUIDANCE) teaches two control tokens:

    [[REACT:<emoji>]]  — add one emoji reaction to the user's message
    [[IGNORE]]         — send nothing at all

parse_response_action() turns a raw LLM reply into a ResponseAction and
also applies a deterministic echo guard: a reply that merely repeats the
user's message (modulo emoji/punctuation/case) is converted to a react
(if the echo carried an emoji) or an ignore — even when the model didn't
use the protocol. Introduced after gemini-3-flash-preview began echoing
no-request messages verbatim (2026-07-13).
"""
from __future__ import annotations

import re
import string
from dataclasses import dataclass

RESPONSE_ACTION_GUIDANCE = (
    "Response actions: if the user's message contains no clear question, request, or "
    "instruction for you (a casual aside, a joke, a reaction to the conversation, or a "
    "lone word/phrase with no context), do NOT answer with text and NEVER repeat or "
    "paraphrase their message back to them. Instead respond with exactly "
    "[[REACT:<emoji>]] (for example [[REACT:😂]]) to add one fitting emoji reaction to "
    "their message, or exactly [[IGNORE]] to stay silent. Reply with normal text only "
    "when the message asks for, or clearly invites, a response."
)

_IGNORE_RE = re.compile(r"\[\[\s*IGNORE\s*\]\]", re.IGNORECASE)
# Payload cap 64: custom Discord emoji (<a:name:id>) run up to ~60 chars
# (32-char name + 20-digit id + syntax).
_REACT_RE = re.compile(r"\[\[\s*REACT\s*:\s*([^\]\s]{1,64})\s*\]\]", re.IGNORECASE)
# Anything REACT-shaped, however malformed the payload (too long, spaces, empty) —
# used for stripping and for the fallback-to-ignore rule.
_REACT_ANY_RE = re.compile(r"\[\[\s*REACT\s*:[^\]]*\]\]", re.IGNORECASE)

# Common emoji blocks (misc symbols, dingbats, emoticons, transport, supplemental).
_EMOJI_BASE = (
    "☀-➿"
    "\U0001f300-\U0001f5ff"
    "\U0001f600-\U0001f64f"
    "\U0001f680-\U0001f6ff"
    "\U0001f900-\U0001f9ff"
    "\U0001fa70-\U0001faff"
)
# For normalization: strip emoji plus their combining machinery (skin tones,
# regional indicators, ZWJ, variation selectors).
_EMOJI_RE = re.compile(
    "["
    + _EMOJI_BASE +
    "\U0001f1e6-\U0001f1ff"  # regional indicators (flags)
    "\U0001f3fb-\U0001f3ff"  # skin-tone modifiers
    "\\u200d\\ufe0e\\ufe0f"  # ZWJ, variation selectors
    "]"
)
# For extraction: match a whole reactable sequence — a flag pair, or a base
# emoji with optional skin tone / variation selector. (Full ZWJ families are
# not reassembled; a failed reaction downstream degrades to silence.)
_EMOJI_SEQ_RE = re.compile(
    "(?:"
    "[\U0001f1e6-\U0001f1ff]{2}"
    "|[" + _EMOJI_BASE + "][\U0001f3fb-\U0001f3ff]?\\ufe0f?"
    ")"
)

_PUNCT_TABLE = str.maketrans("", "", string.punctuation + "…“”‘’—–")


@dataclass
class ResponseAction:
    """What the bot should do with an LLM reply."""

    kind: str  # "reply" | "react" | "ignore"
    text: str = ""
    emoji: str | None = None


def _normalize(text: str) -> str:
    """Casefold and drop emoji/punctuation/extra whitespace for echo comparison."""
    text = _EMOJI_RE.sub("", text)
    text = text.translate(_PUNCT_TABLE)
    return " ".join(text.casefold().split())


def parse_response_action(
    reply: str, user_content: str | None = None
) -> ResponseAction:
    """Classify an LLM reply as a normal reply, an emoji reaction, or silence."""
    raw = reply or ""
    react_match = _REACT_RE.search(raw)
    has_ignore = bool(_IGNORE_RE.search(raw))
    has_any_react = bool(_REACT_ANY_RE.search(raw))

    residual = _REACT_ANY_RE.sub("", raw)
    residual = _IGNORE_RE.sub("", residual).strip()

    if not residual:
        if react_match:
            return ResponseAction(kind="react", emoji=react_match.group(1))
        if has_ignore or has_any_react:
            # [[IGNORE]], or a REACT token too malformed to honor.
            return ResponseAction(kind="ignore")
        # Genuinely empty reply — preserve existing empty-reply handling.
        return ResponseAction(kind="reply", text="")

    # Echo guard: reply that just repeats the user's message.
    if user_content is not None:
        user_norm = _normalize(user_content)
        if user_norm and _normalize(residual) == user_norm:
            emoji_in_reply = _EMOJI_SEQ_RE.findall(raw)
            if emoji_in_reply:
                return ResponseAction(kind="react", emoji=emoji_in_reply[-1])
            return ResponseAction(kind="ignore")

    return ResponseAction(kind="reply", text=residual)
