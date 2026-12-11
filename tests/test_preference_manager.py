"""Tests for PreferenceManager intent detection and preference listings."""
import pytest

from app.preference_manager import PreferenceIntent, PreferenceManager
from app.storage import Storage


@pytest.fixture
def manager():
    return PreferenceManager(storage=None)


@pytest.mark.parametrize("message,expected_key", [
    ("What should you call me?", "name"),
    ("Remember what to call me?", "name"),
    ("What's my preferred name?", "name"),
    ("Do you remember my name?", "name"),
    ("What are my pronouns?", "pronouns"),
    ("Do you know my pronouns?", "pronouns"),
])
def test_retrieve_intent_for_preference_questions(manager, message, expected_key):
    result = manager.detect_intent(message)
    assert result.intent == PreferenceIntent.RETRIEVE
    assert result.key == expected_key


@pytest.mark.parametrize("message", [
    "What do you know about me?",
    "What are my preferences?",
    "Do you remember anything about me?",
])
def test_retrieve_intent_for_general_preference_questions(manager, message):
    result = manager.detect_intent(message)
    assert result.intent == PreferenceIntent.RETRIEVE
    assert result.key is None


@pytest.mark.parametrize("message", [
    "Remember our conversation about the API?",
    "Remember the project we started last week?",
    "Do you remember when we talked about deployment?",
    "Do you remember what I said about the schema?",
    "Remember ImageAI?",
    "Can you recall what we decided?",
    "Recall the discussion from yesterday.",
    "Remember when we discussed rate limits?",
])
def test_conversation_recall_is_not_preference_retrieval(manager, message):
    result = manager.detect_intent(message)
    assert result.intent == PreferenceIntent.UNKNOWN


def test_store_intent_still_detected(manager):
    result = manager.detect_intent("Please remember to call me Leland")
    assert result.intent == PreferenceIntent.STORE
    assert result.key == "name"
    assert result.value == "Leland"


def test_informational_intent_still_detected(manager):
    result = manager.detect_intent("Call me Alex")
    assert result.intent == PreferenceIntent.INFORMATIONAL
    assert result.key == "name"
    assert result.value == "Alex"


@pytest.mark.asyncio
async def test_list_preferences_preserves_scope(tmp_path):
    store = Storage(str(tmp_path / "test.sqlite3"))
    await store.init()
    try:
        mgr = PreferenceManager(store)
        user_id = 123

        await store.store_preference(user_id, 111, "name", "Leland")
        await store.store_preference(user_id, 222, "name", "LG")
        await store.store_preference(user_id, 0, "pronouns", "he/him")

        all_prefs = await mgr.list_preferences(user_id)
        scopes = {(p.key, p.scope_id) for p in all_prefs}
        assert scopes == {("name", 111), ("name", 222), ("pronouns", 0)}

        guild_prefs = await mgr.list_preferences(user_id, scope_id=111)
        assert [(p.key, p.value, p.scope_id) for p in guild_prefs] == [
            ("name", "Leland", 111)
        ]

        dm_prefs = await mgr.list_preferences(user_id, scope_id=0)
        assert [(p.key, p.scope_id) for p in dm_prefs] == [("pronouns", 0)]
    finally:
        await store.close_all_connections()
