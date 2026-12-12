"""Decision model service: named yes/no questions about a text, answered as probabilities."""
from __future__ import annotations

import asyncio
import logging
import math
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

import aiohttp

if TYPE_CHECKING:
    from app.config import DecisionModelSettings

logger = logging.getLogger(__name__)

API_KEY_ENV = "TYPESAFE_API_KEY"
_RETRY_STATUSES = (429, 529)
_MAX_RETRIES = 2
_DEFAULT_BACKOFF_S = 0.5
_MAX_RETRY_AFTER_S = 5.0


class DecisionModelError(Exception):
    """The decision model could not give a usable answer."""


@dataclass(frozen=True)
class Question:
    instructions: str
    type: str = "noul"  # only "noul" is supported in this version


class DecisionModel(Protocol):
    async def decide(self, state: str, questions: dict[str, Question]) -> dict[str, float]: ...


def _retry_delay(headers, attempt: int) -> float:
    raw = headers.get("Retry-After") if headers else None
    try:
        delay = float(raw) if raw is not None else _DEFAULT_BACKOFF_S * (attempt + 1)
    except (TypeError, ValueError):
        delay = _DEFAULT_BACKOFF_S * (attempt + 1)
    return max(0.0, min(delay, _MAX_RETRY_AFTER_S))


def _parse_answers(body, names) -> dict[str, float]:
    answers = body.get("answers") if isinstance(body, dict) else None
    if not isinstance(answers, dict):
        raise DecisionModelError("decision model reply has no answers")
    result: dict[str, float] = {}
    for name in names:
        answer = answers.get(name)
        if not isinstance(answer, dict) or answer.get("type") != "noul":
            raise DecisionModelError(f"decision model gave no usable answer for '{name}'")
        value = answer.get("noul")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise DecisionModelError(f"decision model answer for '{name}' is not a number")
        value = float(value)
        if not math.isfinite(value) or not 0.0 <= value <= 1.0:
            raise DecisionModelError(f"decision model answer for '{name}' is out of range")
        result[name] = value
    return result


class JevDecisionModel:
    """Jev (TypeSafe) provider: POST /v1/systemone."""

    def __init__(self, *, model: str, timeout_s: float, api_key: str | None = None,
                 base_url: str = "https://api.typesafe.ai"):
        self._model = model
        self._timeout_s = timeout_s
        self._api_key = api_key
        self._url = base_url.rstrip("/") + "/v1/systemone"

    @property
    def is_configured(self) -> bool:
        """Whether an API key is available (the key itself is never exposed)."""
        return bool(self._api_key or os.environ.get(API_KEY_ENV))

    async def decide(self, state: str, questions: dict[str, Question]) -> dict[str, float]:
        if not questions:
            raise DecisionModelError("no questions to decide")
        for name, q in questions.items():
            if q.type != "noul":
                raise DecisionModelError(f"question '{name}' has unsupported type '{q.type}'")
        key = self._api_key or os.environ.get(API_KEY_ENV)
        if not key:
            raise DecisionModelError(f"{API_KEY_ENV} is not set")

        payload = {
            "model": self._model,
            "state": state,
            "questions": {
                name: {"type": q.type, "instructions": q.instructions}
                for name, q in questions.items()
            },
        }
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        try:
            body = await asyncio.wait_for(
                self._post_with_retries(payload, headers), timeout=self._timeout_s
            )
        except (asyncio.TimeoutError, TimeoutError):
            logger.error("Decision model request timed out after %ss", self._timeout_s)
            raise DecisionModelError("decision model timed out") from None
        except aiohttp.ClientError as e:
            logger.error("Decision model request failed: %s", type(e).__name__)
            raise DecisionModelError("decision model request failed") from None
        return _parse_answers(body, questions.keys())

    async def _post_with_retries(self, payload: dict, headers: dict):
        timeout = aiohttp.ClientTimeout(total=self._timeout_s)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for attempt in range(_MAX_RETRIES + 1):
                async with session.post(self._url, json=payload, headers=headers) as resp:
                    status = resp.status
                    if status == 200:
                        try:
                            body = await resp.json(content_type=None)
                        except (ValueError, aiohttp.ContentTypeError):
                            logger.error("Decision model returned a 200 reply that is not JSON (status %s)", status)
                            raise DecisionModelError("decision model reply is not JSON") from None
                        if not isinstance(body, dict) or not isinstance(body.get("answers"), dict):
                            keys = sorted(body.keys()) if isinstance(body, dict) else type(body).__name__
                            logger.error("Decision model reply unparseable (status %s, keys %s)", status, keys)
                            raise DecisionModelError("decision model reply is unparseable")
                        return body
                    if status in _RETRY_STATUSES and attempt < _MAX_RETRIES:
                        delay = _retry_delay(resp.headers, attempt)
                    else:
                        logger.error("Decision model request failed with status %s", status)
                        raise DecisionModelError(f"decision model returned status {status}")
                await asyncio.sleep(delay)
        raise DecisionModelError("decision model request failed")  # pragma: no cover


def build_decision_model(settings: "DecisionModelSettings | None") -> DecisionModel | None:
    if settings is None or not settings.enabled:
        return None
    if settings.provider == "jev":
        return JevDecisionModel(model=settings.model, timeout_s=settings.timeout_s)
    logger.error("Unknown decision model provider '%s'; decision model is off", settings.provider)
    return None


def log_startup_state(model: DecisionModel | None) -> None:
    """Log once at startup whether the decision model can be used. Never logs the key."""
    if model is None:
        logger.info("Decision model off")
    elif getattr(model, "is_configured", True):
        logger.info("Decision model ready")
    else:
        logger.warning(
            "Decision model is configured but %s is not set; "
            "public report targets will file every report privately",
            API_KEY_ENV,
        )
