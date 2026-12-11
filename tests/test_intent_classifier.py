"""Tests for app.intent_classifier -- LLM-first intent classification."""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.intent_classifier import IntentClassifier, IntentResult, _casual_fallback


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_litellm_response(content: str):
    """Build a mock litellm response object matching the acompletion shape."""
    message = MagicMock()
    message.content = content

    choice = MagicMock()
    choice.message = message

    response = MagicMock()
    response.choices = [choice]
    return response


# ---------------------------------------------------------------------------
# IntentResult.should_thread
# ---------------------------------------------------------------------------

class TestIntentResultShouldThread:
    def test_bug_report_high_confidence_should_thread(self):
        result = IntentResult(intent="bug_report", confidence=0.9, metadata={})
        assert result.should_thread is True

    def test_bug_report_exactly_threshold_should_thread(self):
        result = IntentResult(intent="bug_report", confidence=0.7, metadata={})
        assert result.should_thread is True

    def test_casual_high_confidence_should_not_thread(self):
        result = IntentResult(intent="casual", confidence=0.95, metadata={})
        assert result.should_thread is False

    def test_bug_report_low_confidence_should_not_thread(self):
        result = IntentResult(intent="bug_report", confidence=0.5, metadata={})
        assert result.should_thread is False

    def test_support_request_high_confidence_should_thread(self):
        result = IntentResult(intent="support_request", confidence=0.8, metadata={})
        assert result.should_thread is True

    def test_feature_request_high_confidence_should_thread(self):
        result = IntentResult(intent="feature_request", confidence=0.75, metadata={})
        assert result.should_thread is True

    def test_search_intent_should_not_thread(self):
        result = IntentResult(intent="search", confidence=0.9, metadata={})
        assert result.should_thread is False


# ---------------------------------------------------------------------------
# IntentClassifier.classify
# ---------------------------------------------------------------------------

class TestIntentClassifierClassify:

    @pytest.mark.asyncio
    @patch("app.intent_classifier.litellm")
    async def test_classify_returns_correct_intent_for_bug_report(self, mock_litellm):
        payload = {
            "intent": "bug_report",
            "confidence": 0.9,
            "project": "ChatMaster",
            "keywords": ["crash", "startup"],
        }
        mock_litellm.acompletion = AsyncMock(
            return_value=_make_litellm_response(json.dumps(payload))
        )

        classifier = IntentClassifier(classifier_model="test-model")
        result = await classifier.classify(
            message_content="The bot crashes on startup",
            author_name="TestUser",
        )

        assert result.intent == "bug_report"
        assert result.confidence == 0.9
        assert result.metadata["project"] == "ChatMaster"
        assert "crash" in result.metadata["keywords"]

    @pytest.mark.asyncio
    @patch("app.intent_classifier.litellm")
    async def test_classify_returns_casual_fallback_on_llm_error(self, mock_litellm):
        mock_litellm.acompletion = AsyncMock(side_effect=RuntimeError("API down"))

        classifier = IntentClassifier(classifier_model="test-model")
        result = await classifier.classify(
            message_content="The bot crashes",
            author_name="TestUser",
        )

        assert result.intent == "casual"
        assert result.confidence == 0.0

    @pytest.mark.asyncio
    @patch("app.intent_classifier.litellm")
    async def test_classify_returns_casual_fallback_on_json_parse_error(self, mock_litellm):
        mock_litellm.acompletion = AsyncMock(
            return_value=_make_litellm_response("this is not json at all")
        )

        classifier = IntentClassifier(classifier_model="test-model")
        result = await classifier.classify(
            message_content="hello world",
            author_name="TestUser",
        )

        assert result.intent == "casual"
        assert result.confidence == 0.0

    @pytest.mark.asyncio
    @patch("app.intent_classifier.litellm")
    async def test_classify_includes_channel_context_in_prompt(self, mock_litellm):
        mock_litellm.acompletion = AsyncMock(
            return_value=_make_litellm_response(
                json.dumps({"intent": "casual", "confidence": 0.5})
            )
        )

        classifier = IntentClassifier(classifier_model="test-model")
        await classifier.classify(
            message_content="hello",
            author_name="TestUser",
            channel_context={
                "channel_name": "support",
                "is_support_channel": True,
            },
        )

        # Verify the user prompt sent to litellm contains channel context
        call_args = mock_litellm.acompletion.call_args
        messages = call_args.kwargs["messages"]
        user_prompt = messages[1]["content"]
        assert "channel=support" in user_prompt
        assert "support_channel=true" in user_prompt

    @pytest.mark.asyncio
    @patch("app.intent_classifier.litellm")
    async def test_classify_normalises_unknown_intent_to_casual(self, mock_litellm):
        mock_litellm.acompletion = AsyncMock(
            return_value=_make_litellm_response(
                json.dumps({"intent": "UNKNOWN_INTENT", "confidence": 0.8})
            )
        )

        classifier = IntentClassifier(classifier_model="test-model")
        result = await classifier.classify(
            message_content="something weird",
            author_name="TestUser",
        )

        assert result.intent == "casual"

    @pytest.mark.asyncio
    @patch("app.intent_classifier.litellm")
    async def test_classify_clamps_confidence_to_valid_range(self, mock_litellm):
        mock_litellm.acompletion = AsyncMock(
            return_value=_make_litellm_response(
                json.dumps({"intent": "bug_report", "confidence": 5.0})
            )
        )

        classifier = IntentClassifier(classifier_model="test-model")
        result = await classifier.classify(
            message_content="bug",
            author_name="TestUser",
        )

        assert result.confidence == 1.0


# ---------------------------------------------------------------------------
# _casual_fallback
# ---------------------------------------------------------------------------

def test_casual_fallback_returns_casual_intent():
    result = _casual_fallback()
    assert result.intent == "casual"
    assert result.confidence == 0.0
    assert result.metadata == {}
