"""Regression tests: the chat path must honor a personality's model_override.

Bug: /be <personality> switched the system prompt but the chat handler's
personality query never selected model_override, so every personality chatted
on the config default model.
"""
from __future__ import annotations

import pytest

from app.discord_client import BBSBot
from app.storage import Storage


def make_bot_with_storage(store: Storage) -> BBSBot:
    bot = object.__new__(BBSBot)
    bot.storage = store
    return bot


async def set_user_personality(store: Storage, user_id: int, guild_id: int | None, profile_id: int) -> None:
    # Mirrors the /be command's insert
    async with store.get_connection() as db:
        await db.execute(
            """
            INSERT INTO user_personalities (user_id, guild_id, profile_id, set_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, guild_id) DO UPDATE SET profile_id=excluded.profile_id, set_at=excluded.set_at
            """,
            (str(user_id), str(guild_id or 0), profile_id, "2026-07-03T00:00:00"),
        )
        await db.commit()


@pytest.mark.asyncio
async def test_resolve_chat_personality_includes_model_override(tmp_path):
    store = Storage(str(tmp_path / "t.sqlite3"))
    await store.init()
    pid = await store.create_personality(
        name="Gemini",
        system_prompt="You are Gemini.",
        created_by=1,
        guild_id=42,
        model_override="gemini/flash",
    )
    await set_user_personality(store, 378, 42, pid)

    bot = make_bot_with_storage(store)
    p = await bot._resolve_chat_personality(378, 42)

    assert p.name == "Gemini"
    assert p.prompt == "You are Gemini."
    assert p.model_override == "gemini/flash"
    assert p.enable_tools is True


@pytest.mark.asyncio
async def test_resolve_chat_personality_without_override_leaves_model_none(tmp_path):
    store = Storage(str(tmp_path / "t.sqlite3"))
    await store.init()
    pid = await store.create_personality(
        name="Plain",
        system_prompt="You are plain.",
        created_by=1,
        guild_id=42,
    )
    await set_user_personality(store, 378, 42, pid)

    bot = make_bot_with_storage(store)
    p = await bot._resolve_chat_personality(378, 42)

    assert p.name == "Plain"
    assert p.model_override is None


@pytest.mark.asyncio
async def test_resolve_chat_personality_defaults_when_user_has_no_personality(tmp_path):
    store = Storage(str(tmp_path / "t.sqlite3"))
    await store.init()

    bot = make_bot_with_storage(store)
    p = await bot._resolve_chat_personality(999, 42)

    assert p.name is None
    assert p.prompt is None
    assert p.model_override is None
    assert p.search_method == "none"
    assert p.enable_search is False
    assert p.enable_tools is True


@pytest.mark.asyncio
async def test_resolve_chat_personality_uses_guild_default_override(tmp_path):
    store = Storage(str(tmp_path / "t.sqlite3"))
    await store.init()
    pid = await store.create_personality(
        name="GuildDefault",
        system_prompt="Guild default prompt.",
        created_by=1,
        guild_id=42,
        model_override="anthropic/opus",
    )
    async with store.get_connection() as db:
        await db.execute(
            "INSERT INTO guild_personality_override (guild_id, profile_id, set_by, set_at) VALUES (?, ?, ?, ?)",
            (str(42), pid, "1", "2026-07-03T00:00:00"),
        )
        await db.commit()

    bot = make_bot_with_storage(store)
    p = await bot._resolve_chat_personality(999, 42)

    assert p.name == "GuildDefault"
    assert p.model_override == "anthropic/opus"


@pytest.mark.asyncio
async def test_notify_empty_llm_response_sends_user_visible_fallback():
    """Regression: an empty LLM response must notify the user, not silently drop."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    bot = object.__new__(BBSBot)
    bot._send_chat_response = AsyncMock()
    message = SimpleNamespace(
        author=SimpleNamespace(id=378),
        channel=SimpleNamespace(id=100),
    )

    await bot._notify_empty_llm_response(message)

    bot._send_chat_response.assert_awaited_once()
    sent_text = bot._send_chat_response.await_args.args[1]
    assert "try again" in sent_text.lower()


@pytest.mark.asyncio
async def test_notify_empty_llm_response_finalizes_progress_message():
    """Regression: the empty-response path must finalize the thinking/progress
    message (done=True) instead of leaving it frozen mid-progress."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    bot = object.__new__(BBSBot)
    bot._send_chat_response = AsyncMock()
    bot._update_progress_message = AsyncMock()
    message = SimpleNamespace(
        author=SimpleNamespace(id=378),
        channel=SimpleNamespace(id=100),
    )
    thinking_msg = SimpleNamespace(id=555)

    await bot._notify_empty_llm_response(
        message,
        thinking_msg=thinking_msg,
        thinking_phrase="💻 Hmm...",
        progress_entries=["🛠️ Tool call: search"],
        elapsed_seconds=2.5,
    )

    bot._update_progress_message.assert_awaited_once()
    kwargs = bot._update_progress_message.await_args.kwargs
    assert kwargs.get("done") is True
    assert bot._update_progress_message.await_args.args[0] is thinking_msg
    bot._send_chat_response.assert_awaited_once()


@pytest.mark.asyncio
async def test_notify_empty_llm_response_without_thinking_msg_still_notifies():
    """No progress message in play (thinking disabled) -> just the notice."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    bot = object.__new__(BBSBot)
    bot._send_chat_response = AsyncMock()
    bot._update_progress_message = AsyncMock()
    message = SimpleNamespace(
        author=SimpleNamespace(id=378),
        channel=SimpleNamespace(id=100),
    )

    await bot._notify_empty_llm_response(message)

    bot._update_progress_message.assert_not_awaited()
    bot._send_chat_response.assert_awaited_once()
