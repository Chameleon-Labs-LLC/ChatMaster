"""Decide whether one report may be filed publicly, and build its redacted public body.

Fixed rules run first; the decision model can only turn "public" into "private".
Log lines in this module never contain report text.
"""
from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from typing import Any, Literal, Sequence

from app.decision_model import DecisionModel, Question
from app.report_interview import CATEGORY_TEMPLATES

logger = logging.getLogger(__name__)

MAX_PUBLIC_DETAILS = 2500
_FOOTER = "---\n*Filed through ChatMaster `/report`. The reporter is not named here.*\n"
_NO_ID_HEADER = "## Report #(assigned on filing)"


@dataclass(frozen=True)
class ReportTarget:
    repo: str
    public: bool
    private_repo: str | None

    @property
    def is_public(self) -> bool:
        return self.public and bool(self.private_repo)


@dataclass(frozen=True)
class VisibilityDecision:
    visibility: Literal["public", "private"]
    reason: str
    probabilities: dict[str, float]


REPORT_QUESTIONS: dict[str, Question] = {
    "personal_data": Question(
        "Does the text contain information about an identifiable person, such as a "
        "real name, a contact detail, an address or an account identifier?"
    ),
    "secret": Question("Does the text contain a credential, key, token or password?"),
    "others_content": Question(
        "Does the text quote or describe messages written by someone other than the author?"
    ),
    "security_issue": Question(
        "Does the text describe a way to bypass access controls, read other users' "
        "data, or otherwise attack the software?"
    ),
}

_SECRET_PATTERNS = [
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY"),
    re.compile(r"(?i)\b(?:password|passwd|pwd|api[_-]?key|secret|token)\s*[=:]\s*\S{3,}"),
    re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{23,28}\.[A-Za-z0-9_-]{6,7}\.[A-Za-z0-9_-]{27,40}(?![A-Za-z0-9_-])"),
]

_PERSONAL_PATTERNS = [
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    re.compile(r"(?i)\bdiscord\.gg/\S+"),
    re.compile(r"(?i)\bdiscord(?:app)?\.com/invite/\S+"),
    re.compile(r"<(?:@[!&]?|#)\d{15,25}>"),
]


def _matches(patterns: list[re.Pattern[str]], text: str) -> bool:
    return any(p.search(text) for p in patterns)


def _valid_probabilities(result: Any) -> bool:
    if not isinstance(result, dict):
        return False
    for name in REPORT_QUESTIONS:
        value = result.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        if not math.isfinite(value) or not 0.0 <= value <= 1.0:
            return False
    return True


async def decide_report_visibility(
    *,
    target: ReportTarget,
    text: str,
    reporter_choice: Literal["public", "private"] | None,
    labels: Sequence[str],
    has_attachment: bool,
    from_dm: bool,
    from_thread: bool,
    can_ask_consent: bool,
    decision_model: DecisionModel | None,
    max_probability: float = 0.2,
) -> VisibilityDecision:
    def private(reason: str, probabilities: dict[str, float] | None = None) -> VisibilityDecision:
        return VisibilityDecision("private", reason, probabilities or {})

    if not target.is_public:
        return private("target_private")
    if from_thread:
        return private("thread_source")
    if not can_ask_consent:
        return private("no_consent")
    if reporter_choice == "private":
        return private("reporter_choice")
    if any(str(label).lower() == "security" for label in labels):
        return private("security_label")
    if has_attachment:
        return private("has_attachment")
    if from_dm:
        return private("from_dm")
    if _matches(_SECRET_PATTERNS, text):
        return private("secret_pattern")
    if _matches(_PERSONAL_PATTERNS, text):
        return private("personal_pattern")
    if decision_model is None:
        return private("model_unavailable")

    try:
        result = await decision_model.decide(text, REPORT_QUESTIONS)
    except Exception as exc:  # fail closed on any model failure
        logger.error("Decision model failed for a report (%s)", type(exc).__name__)
        return private("model_error")
    if not _valid_probabilities(result):
        logger.error("Decision model gave an unusable answer for a report")
        return private("model_error")

    probabilities = {name: float(result[name]) for name in REPORT_QUESTIONS}
    if any(p >= max_probability for p in probabilities.values()):
        return private("model_flagged", probabilities)
    return VisibilityDecision("public", "eligible", probabilities)


def screening_text(title: str, details: str | None) -> str:
    return f"{title}\n{details}" if details else title


def _field_values(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if v]
    return [str(value)] if value else []


def screening_text_for_draft(draft: dict) -> str:
    parts = [str(draft.get("title") or ""), str(draft.get("description") or "")]
    for value in (draft.get("fields") or {}).values():
        parts.extend(_field_values(value))
    return "\n".join(p for p in parts if p)


def _header(report_id: int | None) -> str:
    return _NO_ID_HEADER if report_id is None else f"## Report #{report_id}"


def build_public_body(*, report_id: int | None, category: str, details: str | None) -> str:
    lines = [_header(report_id), "", f"**Category**: {category.capitalize()}", ""]
    if details:
        lines += ["### Details", "", details[:MAX_PUBLIC_DETAILS], ""]
    lines.append(_FOOTER)
    return "\n".join(lines)


def build_public_body_for_draft(*, report_id: int | None, draft: dict) -> str:
    category = draft.get("category", "other")
    template = CATEGORY_TEMPLATES.get(category, CATEGORY_TEMPLATES["other"])
    fields = draft.get("fields") or {}
    lines = [_header(report_id), "", f"**Category**: {str(category).capitalize()}", ""]
    description = draft.get("description")
    if description:
        lines += [str(description), ""]
    for field_name in template.get("priority_order", []):
        value = fields.get(field_name)
        if not value:
            continue
        config = template["fields"].get(field_name, {})
        lines.append(f"### {config.get('description', field_name.replace('_', ' ').title())}")
        if isinstance(value, list):
            lines += [f"{i + 1}. {v}" for i, v in enumerate(value)]
        else:
            lines.append(str(value))
        lines.append("")
    lines.append(_FOOTER)
    return "\n".join(lines)
