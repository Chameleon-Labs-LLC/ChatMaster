"""
Screenshot description generator using multimodal LLMs.

This module provides AI-powered descriptions of screenshots for bug reports.
Uses fast, cost-efficient models (GPT-4o-mini or Claude Haiku) to generate
concise 2-3 sentence descriptions focusing on UI elements and error messages.
"""

import base64
import logging
import time
from typing import Any, Callable, Optional

import aiohttp

from app.model_registry import resolve

log = logging.getLogger(__name__)

# Supported image content types
SUPPORTED_IMAGE_TYPES = {
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/gif",
    "image/webp",
}

# Maximum file size (10MB)
MAX_FILE_SIZE = 10 * 1024 * 1024

# Rate limiting: track per-user description requests
# Key: user_id, Value: list of timestamps
_rate_limit_cache: dict[int, list[float]] = {}
RATE_LIMIT_WINDOW = 60  # seconds
RATE_LIMIT_MAX = 3  # max descriptions per window


class ScreenshotDescriber:
    """Generates AI descriptions of screenshots for bug reports."""

    def __init__(self, llm_client):
        """
        Initialize with an LLM client.

        Args:
            llm_client: Instance of LLMClient from app.llm_client
        """
        self.llm_client = llm_client

    def _build_prompt(
        self,
        project: str | None = None,
        category: str | None = None,
        title: str | None = None,
        details: str | None = None,
    ) -> str:
        """Build a context-aware prompt for screenshot description."""
        prompt_parts = []

        # Add context if provided
        if project or category or title or details:
            prompt_parts.append("Context for this bug report:")
            if project:
                prompt_parts.append(f"- Project: {project}")
            if category:
                prompt_parts.append(f"- Category: {category}")
            if title:
                prompt_parts.append(f"- Title: {title}")
            if details:
                # Truncate long details
                truncated = details[:300] + "..." if len(details) > 300 else details
                prompt_parts.append(f"- Details: {truncated}")
            prompt_parts.append("")

        prompt_parts.append(
            "Describe this screenshot in relation to the bug report above. Focus on:\n"
            "- UI elements relevant to the reported issue\n"
            "- Any error messages, warnings, or unexpected states shown\n"
            "- Visual evidence that supports or illustrates the report\n\n"
            "Be concise (2-3 sentences max). Relate your description to the reported issue."
        )

        return "\n".join(prompt_parts)

    def _check_rate_limit(self, user_id: int) -> bool:
        """
        Check if user is within rate limits.

        Returns:
            True if request is allowed, False if rate limited
        """
        now = time.time()

        # Clean old entries
        if user_id in _rate_limit_cache:
            _rate_limit_cache[user_id] = [
                t for t in _rate_limit_cache[user_id]
                if now - t < RATE_LIMIT_WINDOW
            ]
        else:
            _rate_limit_cache[user_id] = []

        # Check limit
        if len(_rate_limit_cache[user_id]) >= RATE_LIMIT_MAX:
            return False

        # Record this request
        _rate_limit_cache[user_id].append(now)
        return True

    def validate_attachment(
        self,
        content_type: str | None,
        file_size: int,
        filename: str,
    ) -> tuple[bool, str]:
        """
        Validate an attachment for screenshot description.

        Args:
            content_type: MIME type of the file
            file_size: Size in bytes
            filename: Original filename

        Returns:
            Tuple of (is_valid, error_message)
        """
        # Check content type
        if content_type and content_type.lower() not in SUPPORTED_IMAGE_TYPES:
            return False, f"Unsupported file type: {content_type}. Supported: PNG, JPEG, GIF, WebP"

        # Infer from filename if content_type not provided
        if not content_type:
            ext = filename.lower().split(".")[-1] if "." in filename else ""
            if ext not in {"png", "jpg", "jpeg", "gif", "webp"}:
                return False, f"Unsupported file extension: .{ext}"

        # Check file size
        if file_size > MAX_FILE_SIZE:
            size_mb = file_size / (1024 * 1024)
            return False, f"File too large: {size_mb:.1f}MB (max 10MB)"

        return True, ""

    async def download_image(self, url: str) -> tuple[bytes | None, str | None]:
        """
        Download image from URL (e.g., Discord CDN).

        Args:
            url: URL to download from

        Returns:
            Tuple of (image_bytes, error_message)
        """
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                    if resp.status != 200:
                        return None, f"Failed to download: HTTP {resp.status}"

                    # Check content length
                    content_length = resp.headers.get("Content-Length")
                    if content_length and int(content_length) > MAX_FILE_SIZE:
                        return None, "File too large"

                    data = await resp.read()
                    if len(data) > MAX_FILE_SIZE:
                        return None, "File too large"

                    return data, None
        except aiohttp.ClientError as e:
            log.warning("Failed to download image: %s", e)
            return None, f"Download failed: {e}"
        except Exception as e:
            log.exception("Unexpected error downloading image")
            return None, str(e)

    async def describe_screenshot(
        self,
        image_bytes: bytes,
        content_type: str,
        user_id: int,
        *,
        skip_rate_limit: bool = False,
        project: str | None = None,
        category: str | None = None,
        title: str | None = None,
        details: str | None = None,
        before_send: Callable[[], Any] | None = None,
    ) -> tuple[str | None, str | None]:
        """
        Generate an AI description of a screenshot.

        ``before_send`` is passed to ``llm_client.complete``: it runs right
        before the image is sent, and if it raises nothing is sent and no
        description is returned (ops #182).

        Args:
            image_bytes: Raw image data
            content_type: MIME type (e.g., "image/png")
            user_id: Discord user ID for rate limiting
            skip_rate_limit: If True, bypass rate limiting
            project: Project name for context (e.g., "ChatMaster")
            category: Report category (e.g., "Error", "Suggestion")
            title: Report title provided by user
            details: Report details provided by user

        Returns:
            Tuple of (description, error_message)
            - On success: (description_text, None)
            - On failure: (None, error_message)
        """
        # Too big to send: nothing goes to the model (and no rate-limit slot
        # is used).
        if len(image_bytes) > MAX_FILE_SIZE:
            return None, "Image too large to describe"
        # Rate limit check
        if not skip_rate_limit and not self._check_rate_limit(user_id):
            return None, "Rate limited: max 3 screenshot descriptions per minute"

        try:
            # Encode image as base64
            b64_image = base64.b64encode(image_bytes).decode("utf-8")

            # Build context-aware prompt
            prompt = self._build_prompt(
                project=project,
                category=category,
                title=title,
                details=details,
            )

            # Build multimodal message
            messages = [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:{content_type};base64,{b64_image}",
                            },
                        },
                        {
                            "type": "text",
                            "text": prompt,
                        },
                    ],
                }
            ]

            # Use a fast, cheap model for descriptions (current mini, resolved from registry)
            model = resolve("openai", "gpt-mini")

            response = await self.llm_client.complete(
                user_id=user_id,
                messages=messages,
                temperature=0.3,  # More deterministic
                max_tokens=200,  # Keep it concise
                system_prompt_override=(
                    "You are an assistant that describes screenshots attached to "
                    "bug reports. Respond with only the description."
                ),
                enable_tools=False,
                model_override=model,
                before_send=before_send,
            )

            if response:
                description = response.strip()
                # Truncate if somehow too long
                if len(description) > 500:
                    description = description[:497] + "..."
                return description, None
            else:
                return None, "No response from AI model"

        except Exception as e:
            log.exception("Error generating screenshot description")
            return None, f"AI description failed: {e}"

    async def describe_from_url(
        self,
        url: str,
        content_type: str,
        user_id: int,
        *,
        skip_rate_limit: bool = False,
        project: str | None = None,
        category: str | None = None,
        title: str | None = None,
        details: str | None = None,
    ) -> tuple[str | None, str | None]:
        """
        Download and describe a screenshot from a URL.

        Convenience method that combines download and description.

        Args:
            url: URL to download from
            content_type: MIME type
            user_id: Discord user ID
            skip_rate_limit: Bypass rate limiting
            project: Project name for context
            category: Report category
            title: Report title
            details: Report details

        Returns:
            Tuple of (description, error_message)
        """
        # Download
        image_bytes, error = await self.download_image(url)
        if error or image_bytes is None:
            return None, error or "Failed to download image"

        # Describe
        return await self.describe_screenshot(
            image_bytes,
            content_type,
            user_id,
            skip_rate_limit=skip_rate_limit,
            project=project,
            category=category,
            title=title,
            details=details,
        )


# Singleton instance (initialized on first use)
_describer_instance: Optional[ScreenshotDescriber] = None


def get_screenshot_describer(llm_client) -> ScreenshotDescriber:
    """
    Get or create the screenshot describer singleton.

    Args:
        llm_client: LLM client to use for descriptions

    Returns:
        ScreenshotDescriber instance
    """
    global _describer_instance
    if _describer_instance is None:
        _describer_instance = ScreenshotDescriber(llm_client)
    return _describer_instance
