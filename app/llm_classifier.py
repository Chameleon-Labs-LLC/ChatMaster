"""
LLM-based classification for neutral yes/no/maybe queries.

This module provides a lightweight classification interface for determining
user intent without the personality-colored responses of the main chatbot.
"""
import logging
from typing import Literal, Optional

from app.config import LLMSettings

log = logging.getLogger("llm_classifier")
log_interactions = logging.getLogger("llm.interactions")


class LLMClassifier:
    """Performs neutral classification queries using LLM."""

    CLASSIFICATION_SYSTEM_PROMPT = (
        "You are a classification assistant. Analyze the user's message and context carefully. "
        "Respond with ONLY one word: YES, NO, or MAYBE. "
        "- YES: The user clearly wants this action or is asking about this topic. "
        "- NO: The user clearly does NOT want this action or is NOT asking about this topic. "
        "- MAYBE: Ambiguous or unclear intent."
    )

    def __init__(self, settings: LLMSettings):
        self.settings = settings
        # Defer import to runtime
        try:
            import litellm  # type: ignore
        except Exception as e:  # pragma: no cover
            log.error("litellm not installed: %s", e)
            raise
        self._litellm = litellm

        # Configure litellm
        try:
            self._litellm.drop_params = True  # type: ignore[attr-defined]
            self._litellm.suppress_debug_info = True  # type: ignore[attr-defined]
        except Exception:
            pass

        # Set API keys
        import os
        if settings.openai_api_key and not os.environ.get("OPENAI_API_KEY"):
            os.environ["OPENAI_API_KEY"] = settings.openai_api_key
        if settings.anthropic_api_key and not os.environ.get("ANTHROPIC_API_KEY"):
            os.environ["ANTHROPIC_API_KEY"] = settings.anthropic_api_key
        if settings.gemini_api_key and not os.environ.get("GEMINI_API_KEY"):
            os.environ["GEMINI_API_KEY"] = settings.gemini_api_key

        self._api_base = settings.api_base or None
        self._model = settings.model
        self._timeout = settings.timeout_s or 10  # Shorter timeout for classification

    async def classify(
        self,
        question: str,
        context: Optional[str] = None,
    ) -> Literal["YES", "NO", "MAYBE"]:
        """
        Perform a classification query.

        Args:
            question: The yes/no question to ask (e.g., "Is the user asking about Discord invites?")
            context: Optional context to help classification (e.g., recent messages)

        Returns:
            "YES", "NO", or "MAYBE"
        """
        # Build user message
        user_content = f"Question: {question}"
        if context:
            user_content += f"\n\nContext:\n{context}"

        messages = [
            {"role": "system", "content": self.CLASSIFICATION_SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ]

        kwargs = {
            "model": self._model,
            "messages": messages,
            "timeout": self._timeout,
            "max_tokens": 10,  # Only need one word
            "temperature": 0.0,  # Deterministic classification
        }
        if self._api_base:
            kwargs["api_base"] = self._api_base

        try:
            # Log the full classification request
            log_interactions.info("CLASSIFIER_REQUEST question=%s", question)
            if context:
                log_interactions.info("  CLASSIFIER_CONTEXT: %s", context)

            resp = await self._litellm.acompletion(**kwargs)
            content = resp["choices"][0]["message"]["content"].strip().upper()

            # Extract YES/NO/MAYBE from response
            result: Literal["YES", "NO", "MAYBE"]
            if "YES" in content:
                result = "YES"
            elif "NO" in content:
                result = "NO"
            else:
                result = "MAYBE"

            # Log the full classification result
            log_interactions.info("CLASSIFIER_RESPONSE result=%s raw_response=%s", result, content)
            return result

        except Exception as e:
            log.error("Classification query failed: %s", e, exc_info=True)
            return "MAYBE"  # Default to uncertain on error

    async def query(
        self,
        prompt: str,
        max_tokens: int = 50,
        system_prompt: Optional[str] = None,
    ) -> str:
        """
        Perform a raw LLM query and return the response text.

        Unlike classify(), this returns the raw response for custom parsing.

        Args:
            prompt: The prompt to send
            max_tokens: Maximum tokens in response (default 50)
            system_prompt: Optional custom system prompt

        Returns:
            Raw response text from the LLM
        """
        messages = [
            {"role": "system", "content": system_prompt or "You are a helpful assistant. Be concise."},
            {"role": "user", "content": prompt},
        ]

        kwargs = {
            "model": self._model,
            "messages": messages,
            "timeout": self._timeout,
            "max_tokens": max_tokens,
            "temperature": 0.0,
        }
        if self._api_base:
            kwargs["api_base"] = self._api_base

        try:
            log_interactions.info("CLASSIFIER_QUERY prompt=%s", prompt[:100])
            try:
                resp = await self._litellm.acompletion(**kwargs)
            except Exception as e:
                msg = str(e)
                if "temperature" in kwargs and (
                    "`temperature` is deprecated" in msg
                    or "'temperature' does not support" in msg
                ):
                    retry_kwargs = {k: v for k, v in kwargs.items() if k != "temperature"}
                    if "max_tokens" in retry_kwargs and "'max_completion_tokens'" in msg:
                        retry_kwargs["max_completion_tokens"] = retry_kwargs.pop("max_tokens")
                    log.warning(
                        "Model %s rejected temperature; retrying without it", kwargs.get("model")
                    )
                    resp = await self._litellm.acompletion(**retry_kwargs)
                else:
                    raise
            content = resp["choices"][0]["message"]["content"]
            if content is None:
                log.warning("LLM returned None content (possible refusal or thinking-only response)")
                raise ValueError("LLM returned empty/null content")
            content = content.strip()
            log_interactions.info("CLASSIFIER_QUERY_RESPONSE: %s", content)
            return content
        except Exception as e:
            log.error("LLM query failed: %s", e, exc_info=True)
            raise