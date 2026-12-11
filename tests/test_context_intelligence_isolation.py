from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.context_intelligence import ContextIntelligence


def _settings():
    return SimpleNamespace(
        openai_api_key=None,
        anthropic_api_key=None,
        gemini_api_key=None,
    )


@pytest.mark.asyncio
async def test_search_for_candidates_stays_in_conversation_by_default():
    storage = MagicMock()
    storage._embedding_service = None
    storage.search_messages_fts = AsyncMock(
        return_value=[(1, "2026-04-14T00:00:00+00:00", "user", "thread-local result", 0.1)]
    )
    ci = ContextIntelligence(storage=storage, settings=_settings(), mini_model="gpt-5.4-mini")
    ci._litellm = None

    results = await ci._search_for_candidates(
        user_id=7,
        queries=["login crash"],
        scope_id=42,
        channel_id=100,
        conversation_id="thread:777",
        limit=5,
        allow_broad_public_search=False,
    )

    assert results[0]["content"] == "thread-local result"
    kwargs = storage.search_messages_fts.await_args.kwargs
    assert kwargs["conversation_id"] == "thread:777"
    assert kwargs["allow_cross_scope"] is False


@pytest.mark.asyncio
async def test_search_for_candidates_allows_broad_scope_only_when_explicit():
    storage = MagicMock()
    storage._embedding_service = None
    storage.search_messages_fts = AsyncMock(
        return_value=[(1, "2026-04-14T00:00:00+00:00", "user", "broader result", 0.1)]
    )
    ci = ContextIntelligence(storage=storage, settings=_settings(), mini_model="gpt-5.4-mini")
    ci._litellm = None

    results = await ci._search_for_candidates(
        user_id=7,
        queries=["search other public channels for login crash"],
        scope_id=42,
        channel_id=100,
        conversation_id="thread:777",
        limit=5,
        allow_broad_public_search=True,
    )

    assert results[0]["content"] == "broader result"
    kwargs = storage.search_messages_fts.await_args.kwargs
    assert kwargs["conversation_id"] is None
    assert kwargs["allow_cross_scope"] is True


@pytest.mark.asyncio
async def test_search_for_candidates_disables_hybrid_search_for_scoped_conversations():
    storage = MagicMock()
    storage._embedding_service = SimpleNamespace(hybrid_search=AsyncMock(return_value=[]))
    storage.search_messages_fts = AsyncMock(
        return_value=[(1, "2026-04-14T00:00:00+00:00", "user", "scoped fts result", 0.1)]
    )
    ci = ContextIntelligence(storage=storage, settings=_settings(), mini_model="gpt-5.4-mini")
    ci._litellm = None

    results = await ci._search_for_candidates(
        user_id=7,
        queries=["login crash"],
        scope_id=42,
        channel_id=100,
        conversation_id="thread:777",
        limit=5,
        allow_broad_public_search=False,
    )

    assert results[0]["content"] == "scoped fts result"
    storage._embedding_service.hybrid_search.assert_not_awaited()
