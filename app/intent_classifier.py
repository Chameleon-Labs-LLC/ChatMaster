"""
LLM-first intent classification for Discord support channels.

Uses litellm to classify incoming messages into support intents (bug reports,
feature requests, help requests, etc.) with confidence scoring and entity
extraction.  Designed for use in support-bot channels where automatic thread
creation and routing depend on understanding what a user is asking for.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

import litellm  # type: ignore

from app.time_utils import utcnow, now_iso

log = logging.getLogger("intent_classifier")

# ---------------------------------------------------------------------------
# Classification prompt  (~200 tokens)
# ---------------------------------------------------------------------------

CLASSIFICATION_SYSTEM_PROMPT = (
    "You classify Discord messages into support intents. Respond with JSON only.\n"
    "\n"
    "Intents:\n"
    "- bug_report: User reports a bug, error, crash, or broken feature\n"
    "- support_request: User asks for help, troubleshooting, \"how do I\" questions\n"
    "- feature_request: User suggests a new feature or enhancement\n"
    "- search: User wants to find past messages or information\n"
    "- preference: User states a preference (\"call me X\", \"remember that I...\")\n"
    "- report: User wants to create a formal report\n"
    "- hush: User asks the bot to be quiet\n"
    "- invite: User asks about invites or joining\n"
    "- casual: General chat, greetings, off-topic\n"
    "\n"
    'Respond: {"intent": "...", "confidence": 0.0-1.0, "project": "name or null", "keywords": ["..."]}'
)

# Valid intent values used for fallback validation.
_VALID_INTENTS = frozenset({
    "support_request",
    "bug_report",
    "feature_request",
    "search",
    "preference",
    "report",
    "hush",
    "invite",
    "casual",
})

# Intents that should trigger automatic thread creation.
_THREADABLE_INTENTS = frozenset({
    "support_request",
    "bug_report",
    "feature_request",
})


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class IntentResult:
    """Result of an LLM-based intent classification."""

    intent: str        # one of _VALID_INTENTS
    confidence: float  # 0.0 - 1.0
    metadata: dict = field(default_factory=dict)  # extracted entities

    @property
    def should_thread(self) -> bool:
        """Whether this intent should trigger auto-thread creation."""
        return self.should_thread_at(0.7)

    def should_thread_at(self, confidence_threshold: float) -> bool:
        return (
            self.intent in _THREADABLE_INTENTS
            and self.confidence >= confidence_threshold
        )


def _casual_fallback() -> IntentResult:
    """Return a safe fallback result when classification fails."""
    return IntentResult(intent="casual", confidence=0.0, metadata={})


# ---------------------------------------------------------------------------
# Classifier
# ---------------------------------------------------------------------------

class IntentClassifier:
    """Classify Discord messages into support intents via an LLM call.

    Parameters
    ----------
    classifier_model:
        The litellm model identifier used for classification (e.g.
        ``"gpt-5.4-mini"``).  Should be a fast, cheap model.
    projects:
        Optional list of known project names.  When supplied the LLM is
        told about them so it can match project mentions in messages.
    """

    def __init__(
        self,
        classifier_model: str = "gpt-5.4-mini",
        projects: list[str] | None = None,
    ) -> None:
        self.model = classifier_model
        self.projects = projects or []

        # Pre-build the system prompt (optionally augmented with project list).
        self._system_prompt = CLASSIFICATION_SYSTEM_PROMPT
        if self.projects:
            project_list = ", ".join(self.projects)
            self._system_prompt += (
                f"\n\nKnown projects: {project_list}. "
                "Match the \"project\" field to one of these if mentioned."
            )

        # Configure litellm to drop unsupported params quietly.
        try:
            litellm.drop_params = True  # type: ignore[attr-defined]
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def classify(
        self,
        message_content: str,
        author_name: str,
        channel_context: dict[str, Any] | None = None,
    ) -> IntentResult:
        """Classify a Discord message into a support intent.

        Parameters
        ----------
        message_content:
            The raw text of the Discord message.
        author_name:
            Display name of the message author.
        channel_context:
            Optional dict with contextual hints.  Recognised keys:
            ``is_support_channel``, ``is_thread``, ``is_dm``,
            ``channel_name``.

        Returns
        -------
        IntentResult
            The classified intent with confidence and extracted metadata.
            On any error the fallback ``casual`` intent is returned with
            confidence ``0.0``.
        """
        user_prompt = self._build_user_prompt(
            message_content, author_name, channel_context,
        )

        try:
            response = await litellm.acompletion(
                model=self.model,
                messages=[
                    {"role": "system", "content": self._system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0,
                max_tokens=150,
            )
        except Exception:
            log.exception("LLM call failed during intent classification")
            return _casual_fallback()

        return self._parse_response(response)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _build_user_prompt(
        self,
        message_content: str,
        author_name: str,
        channel_context: dict[str, Any] | None,
    ) -> str:
        """Assemble the user-role prompt sent to the classifier LLM."""
        parts: list[str] = [f"Author: {author_name}"]

        if channel_context:
            ctx_pieces: list[str] = []
            if channel_context.get("channel_name"):
                ctx_pieces.append(f"channel={channel_context['channel_name']}")
            if channel_context.get("is_support_channel"):
                ctx_pieces.append("support_channel=true")
            if channel_context.get("is_thread"):
                ctx_pieces.append("is_thread=true")
            if channel_context.get("is_dm"):
                ctx_pieces.append("is_dm=true")
            if ctx_pieces:
                parts.append(f"Context: {', '.join(ctx_pieces)}")

        parts.append(f"Message: {message_content}")
        return "\n".join(parts)

    def _parse_response(self, response: Any) -> IntentResult:
        """Extract and validate the JSON payload from the LLM response."""
        try:
            raw = response.choices[0].message.content.strip()
        except (AttributeError, IndexError):
            log.warning("Unexpected LLM response structure: %r", response)
            return _casual_fallback()

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            log.warning("Failed to parse classifier JSON: %s", raw)
            return _casual_fallback()

        # Validate and normalise fields.
        intent = str(data.get("intent", "casual")).lower()
        if intent not in _VALID_INTENTS:
            log.warning("Unknown intent '%s' from classifier, falling back to casual", intent)
            intent = "casual"

        try:
            confidence = float(data.get("confidence", 0.0))
            confidence = max(0.0, min(1.0, confidence))
        except (TypeError, ValueError):
            confidence = 0.0

        metadata: dict[str, Any] = {}
        if data.get("project"):
            metadata["project"] = data["project"]
        if data.get("keywords"):
            metadata["keywords"] = list(data["keywords"])

        return IntentResult(
            intent=intent,
            confidence=confidence,
            metadata=metadata,
        )
