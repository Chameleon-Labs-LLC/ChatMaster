"""Light proofreading of a report before it is filed (ChatMaster-ops #65).

Before the preview is shown, a model corrects plain spelling, grammar and
punctuation mistakes in the title and details. Only small corrections are
kept: a result that changes much of the text, or that cannot be read, is
dropped and the reporter's own words are used. The preview always shows
what will be filed, and the reporter can go back to their exact wording.
"""
from __future__ import annotations

import difflib
import json
import logging
import re
from typing import Any, NamedTuple, Optional

log = logging.getLogger(__name__)

# The preview shows the first 500 characters of the details and 200 of the
# title. Longer text is filed as written, so every correction is one the
# reporter can see before Confirm (PR 101 review).
MAX_PROOFREAD_CHARS = 500
MAX_PROOFREAD_TITLE_CHARS = 200
# How close a corrected text must stay to the original, as a difflib ratio
# over characters, ignoring case. Spelling fixes keep it high; a rewrite
# does not.
MIN_SIMILARITY = 0.8
# Words the reporter can type, or the button names, to keep their wording.
ORIGINAL_KEYWORDS = ("orig", "original")

PROOFREAD_PROMPT = (
    "You proofread bug reports and suggestions before they are filed. Fix only "
    "clear spelling, grammar, capitalization and punctuation mistakes. Never "
    "change the meaning, add or remove information, reword sentences that are "
    "already correct, or change the tone. Leave exactly as written: code, "
    "commands, file names and paths, URLs, error messages, quoted text, names, "
    "version numbers, and anything inside backticks. If nothing needs fixing, "
    "return the text unchanged. Reply with only a JSON object: "
    '{"title": "<title>", "details": "<details>"}'
)


class Proofread(NamedTuple):
    title: str
    details: str


def _similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a.lower(), b.lower(), autojunk=False).ratio()


def _parse(raw: str) -> Optional[dict]:
    text = (raw or "").strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# Code: fenced blocks and inline spans, whatever their backtick count.
# A run of N backticks opens a span that only a run of exactly N closes, so
# a span keeps any shorter runs inside it (CommonMark code spans).
_CODE = re.compile(r"(?<!`)(`+)(?!`)[\s\S]*?(?<!`)\1(?!`)")
_URL = re.compile(r"https?://\S+")


def _protected(text: str) -> list:
    return sorted(m.group(0) for m in _CODE.finditer(text)) + sorted(_URL.findall(text))


def _kept(original: str, corrected: Any, max_len: int) -> Optional[str]:
    """The corrected text when it is a small change of ``original`` that
    still fits in ``max_len`` (what the preview shows)."""
    if not original.strip():
        # Nothing to proofread: an empty title or details stays as written,
        # whatever the model returned, and does not stop the other field.
        return original.strip()
    if not isinstance(corrected, str):
        return None
    corrected = corrected.strip()
    if not corrected or len(corrected) > max_len:
        return None
    if _similar(original, corrected) < MIN_SIMILARITY:
        return None
    # A few characters either way are always fine, so "bug" -> "Bug." in a
    # short title is not counted as a rewrite.
    if (abs(len(corrected) - len(original)) > 3
            and not 0.8 <= len(corrected) / max(1, len(original)) <= 1.25):
        return None
    # Code (any number of backticks) and URLs must survive unchanged.
    if _protected(original) != _protected(corrected):
        return None
    return corrected


async def proofread_report(classifier: Any, title: str, details: str,
                           model: Optional[str] = None) -> Optional[Proofread]:
    """The corrected title and details, or None when nothing changed, the
    result was not a small correction, or the model could not be reached.

    ``classifier`` is an ``LLMClassifier`` (its ``query``); None skips the
    pass. ``model`` picks the model for this call (the bot passes
    ``llm.feedback_model``, a small fast model, so proofreading doesn't
    depend on the default chat model); None uses the classifier's own.
    A failure is logged and never stops the report.
    """
    if (classifier is None or len(details or "") > MAX_PROOFREAD_CHARS
            or len(title or "") > MAX_PROOFREAD_TITLE_CHARS):
        return None
    prompt = json.dumps({"title": title or "", "details": details or ""}, ensure_ascii=False)
    try:
        raw = await classifier.query(
            prompt,
            max_tokens=max(256, (len(title or "") + len(details or "")) // 2 + 200),
            system_prompt=PROOFREAD_PROMPT,
            **({"model": model} if model else {}),
        )
    except Exception:
        log.warning("Report proofreading failed; filing the reporter's own words", exc_info=True)
        return None
    data = _parse(raw)
    if data is None:
        log.info("Report proofreading returned no readable JSON; keeping the original")
        return None
    new_title = _kept(title or "", data.get("title"), MAX_PROOFREAD_TITLE_CHARS)
    new_details = _kept(details or "", data.get("details"), MAX_PROOFREAD_CHARS)
    if new_title is None or new_details is None:
        log.info("Report proofreading changed too much; keeping the original")
        return None
    if new_title == (title or "").strip() and new_details == (details or "").strip():
        return None
    return Proofread(new_title, new_details)


# Words that may come with orig / original in a request to keep the wording
# ("use original", "keep my original wording"). Any other word, such as a
# question ("what was the original?"), means the message is not the request.
_ORIGINAL_FILLER = ("use", "keep", "my", "the", "wording", "words", "please", "file")


def asks_for_original(text: str) -> bool:
    """True when a short message asks to keep the original wording: orig or
    original, alone or with a few plain words such as "use" or "keep"."""
    if "?" in (text or ""):
        return False
    # Whole words, digits and any letters included, so "orig2" is not orig.
    words = re.findall(r"\w+", (text or "").lower())
    return (
        0 < len(words) <= 4
        and any(w in ORIGINAL_KEYWORDS for w in words)
        and all(w in ORIGINAL_KEYWORDS or w in _ORIGINAL_FILLER for w in words)
    )
