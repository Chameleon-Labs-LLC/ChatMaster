"""Tests for app.screenshot_describer LLM integration."""

from unittest.mock import AsyncMock, create_autospec

import pytest

import app.screenshot_describer as sd
from app.llm_client import LLMClient
from app.screenshot_describer import ScreenshotDescriber

PNG_BYTES = b"\x89PNG\r\n\x1a\nfakeimagedata"


@pytest.fixture(autouse=True)
def _isolate_rate_limit(monkeypatch):
    monkeypatch.setattr(sd, "_rate_limit_cache", {})
    monkeypatch.setattr(sd, "resolve", lambda provider, alias: "gpt-4o-mini")


@pytest.fixture
def llm_client():
    client = create_autospec(LLMClient, instance=True)
    client.complete = AsyncMock(return_value="A login form showing an error banner.")
    return client


async def test_describe_screenshot_calls_complete(llm_client):
    describer = ScreenshotDescriber(llm_client)

    description, error = await describer.describe_screenshot(
        PNG_BYTES,
        "image/png",
        user_id=12345,
        project="ChatMaster",
        title="Login fails",
    )

    assert error is None
    assert description == "A login form showing an error banner."

    llm_client.complete.assert_awaited_once()
    kwargs = llm_client.complete.await_args.kwargs
    assert kwargs["user_id"] == 12345
    assert kwargs["model_override"] == "gpt-4o-mini"
    assert kwargs["enable_tools"] is False
    assert kwargs["max_tokens"] == 200

    content = kwargs["messages"][0]["content"]
    image_parts = [p for p in content if p["type"] == "image_url"]
    text_parts = [p for p in content if p["type"] == "text"]
    assert image_parts[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "Login fails" in text_parts[0]["text"]


async def test_describe_screenshot_empty_response(llm_client):
    llm_client.complete = AsyncMock(return_value="")
    describer = ScreenshotDescriber(llm_client)

    description, error = await describer.describe_screenshot(
        PNG_BYTES, "image/png", user_id=1
    )

    assert description is None
    assert error == "No response from AI model"


async def test_describe_screenshot_llm_error(llm_client):
    llm_client.complete = AsyncMock(side_effect=RuntimeError("boom"))
    describer = ScreenshotDescriber(llm_client)

    description, error = await describer.describe_screenshot(
        PNG_BYTES, "image/png", user_id=2
    )

    assert description is None
    assert error is not None and "boom" in error


async def test_describe_screenshot_truncates_long_response(llm_client):
    llm_client.complete = AsyncMock(return_value="x" * 600)
    describer = ScreenshotDescriber(llm_client)

    description, error = await describer.describe_screenshot(
        PNG_BYTES, "image/png", user_id=3
    )

    assert error is None
    assert description is not None
    assert len(description) == 500
    assert description.endswith("...")


async def test_describe_screenshot_rate_limited(llm_client):
    describer = ScreenshotDescriber(llm_client)

    for _ in range(sd.RATE_LIMIT_MAX):
        description, error = await describer.describe_screenshot(
            PNG_BYTES, "image/png", user_id=4
        )
        assert error is None

    description, error = await describer.describe_screenshot(
        PNG_BYTES, "image/png", user_id=4
    )
    assert description is None
    assert error is not None and "Rate limited" in error
