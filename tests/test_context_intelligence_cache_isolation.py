from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.context_intelligence import ContextIntelligence, QueryCache


def _settings():
    return SimpleNamespace(
        openai_api_key=None,
        anthropic_api_key=None,
        gemini_api_key=None,
    )


def _ci() -> ContextIntelligence:
    storage = MagicMock()
    storage._embedding_service = None
    return ContextIntelligence(storage=storage, settings=_settings(), mini_model="gpt-5.4-mini")


def _fake_llm(content: str):
    return SimpleNamespace(
        acompletion=AsyncMock(
            return_value={"choices": [{"message": {"content": content}}]}
        )
    )


def _candidates(start_id: int, count: int = 6):
    return [
        {
            "id": start_id + i,
            "type": "message",
            "content": f"content-{start_id + i}",
            "created_at": "2026-07-01T00:00:00+00:00",
            "role": "user",
            "score": 0.1,
        }
        for i in range(count)
    ]


def test_query_cache_isolates_by_context_key():
    cache = QueryCache()
    cache.set(7, "hello", "detect", "value-a", "ctx-a")

    assert cache.get(7, "hello", "detect", "ctx-a") == "value-a"
    assert cache.get(7, "hello", "detect", "ctx-b") is None
    assert cache.get(7, "hello", "detect") is None


@pytest.mark.asyncio
async def test_filter_cache_hit_requires_same_context_and_candidates():
    ci = _ci()
    ci._litellm = _fake_llm('{"selected_ids": [1], "summaries": {"1": "about the bug"}}')

    cands = _candidates(100)
    first = await ci._filter_relevant_context(
        "what about that bug?", cands, max_results=5, user_id=7, context_key="ctx-a"
    )
    assert [c["id"] for c in first] == [100]
    assert first[0]["summary"] == "about the bug"
    assert ci._litellm.acompletion.await_count == 1

    # Same message, same candidates, same context: served from cache
    second = await ci._filter_relevant_context(
        "what about that bug?", cands, max_results=5, user_id=7, context_key="ctx-a"
    )
    assert [c["id"] for c in second] == [100]
    assert second[0]["summary"] == "about the bug"
    assert ci._litellm.acompletion.await_count == 1

    # Same message and candidates in a different retrieval context: no replay
    await ci._filter_relevant_context(
        "what about that bug?", cands, max_results=5, user_id=7, context_key="ctx-b"
    )
    assert ci._litellm.acompletion.await_count == 2


@pytest.mark.asyncio
async def test_filter_cache_does_not_replay_other_candidate_sets():
    ci = _ci()
    ci._litellm = _fake_llm('{"selected_ids": [1], "summaries": {"1": "summary"}}')

    await ci._filter_relevant_context(
        "same message", _candidates(100), max_results=5, user_id=7, context_key="ctx-a"
    )
    assert ci._litellm.acompletion.await_count == 1

    # Same message and candidate count but different candidates: must not
    # replay content selected from the earlier set
    result = await ci._filter_relevant_context(
        "same message", _candidates(200), max_results=5, user_id=7, context_key="ctx-a"
    )
    assert ci._litellm.acompletion.await_count == 2
    assert [c["id"] for c in result] == [200]
    assert result[0]["content"] == "content-200"


@pytest.mark.asyncio
async def test_filter_cache_rebuilds_from_current_candidates():
    ci = _ci()
    ci._litellm = _fake_llm('{"selected_ids": [2], "summaries": {}}')

    cands = _candidates(300)
    first = await ci._filter_relevant_context(
        "rebuild check", cands, max_results=5, user_id=7, context_key="ctx-a"
    )
    assert [c["id"] for c in first] == [301]

    # Cached selection stores identities, not content: a hit re-materializes
    # from the candidate list passed in, so mutating the returned copy has no
    # effect on later results
    first[0]["content"] = "tampered"
    second = await ci._filter_relevant_context(
        "rebuild check", cands, max_results=5, user_id=7, context_key="ctx-a"
    )
    assert second[0]["content"] == "content-301"
    assert ci._litellm.acompletion.await_count == 1
