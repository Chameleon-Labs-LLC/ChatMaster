import pytest

from app.storage import Storage


@pytest.mark.asyncio
async def test_set_and_get_location(tmp_path):
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    await store.set_location(123, 42, "Paris")
    assert await store.get_location(123, 42) == "Paris"

    # Update existing user
    await store.set_location(123, 42, "Berlin")
    assert await store.get_location(123, 42) == "Berlin"

    # Locations are isolated per guild
    await store.set_location(123, 99, "Tokyo")
    assert await store.get_location(123, 42) == "Berlin"
    assert await store.get_location(123, 99) == "Tokyo"


@pytest.mark.asyncio
async def test_bind_and_list_boards(tmp_path):
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    await store.bind_board(11)
    await store.bind_board(22)
    # Duplicate should not create another row
    await store.bind_board(11)

    ids = await store.list_boards()
    assert set(ids) == {11, 22}


@pytest.mark.asyncio
async def test_list_personalities_with_models(tmp_path):
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    await store.create_personality(
        name="Claude", system_prompt="x", created_by=1, guild_id=42,
        model_override="anthropic/claude-opus-4-6",
    )
    await store.create_personality(
        name="Globalbot", system_prompt="x", created_by=1, guild_id=None,
    )
    await store.create_personality(
        name="OtherGuild", system_prompt="x", created_by=1, guild_id=99,
        model_override="gpt-4o",
    )
    gone_id = await store.create_personality(
        name="Gone", system_prompt="x", created_by=1, guild_id=42,
    )
    await store.delete_personality(gone_id, guild_id=42)

    rows = await store.list_personalities_with_models(guild_id=42)
    by_name = {r[1]: r for r in rows}
    # Guild 42 + global; excludes other guilds and soft-deleted
    assert set(by_name) == {"Claude", "Globalbot"}
    assert by_name["Claude"][3] == "anthropic/claude-opus-4-6"
    assert by_name["Globalbot"][3] is None
    assert isinstance(by_name["Claude"][0], int)
    assert by_name["Claude"][2] == "42"  # guild_id stored as TEXT

    # Global-only when no guild given (DMs)
    rows = await store.list_personalities_with_models(guild_id=None)
    assert {r[1] for r in rows} == {"Globalbot"}

