"""Regression tests for issue #130: personality writes need an owner.

A server moderator may edit, delete or restore only that server's
personalities. Global (shared) rows change only for the bot owner
(``cfg.llm.admin_user_ids``). Storage enforces the same scope in the
``WHERE`` clause of every write, so a raw record ID is not enough.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.discord_client import BBSBot
from app.storage import Storage

GUILD_A = 1001
GUILD_B = 2002
OWNER_ID = 9
MOD_ID = 55


@pytest.fixture
async def store(tmp_path):
    s = Storage(str(tmp_path / "own.sqlite3"))
    await s.init()
    yield s
    await s.close_all_connections()


async def _seed(store: Storage) -> dict[str, int]:
    return {
        "global": await store.create_personality(
            name="Sysop", system_prompt="Global prompt.", created_by=OWNER_ID, guild_id=None,
            description="Shared sysop",
        ),
        "a": await store.create_personality(
            name="Helper", system_prompt="A prompt.", created_by=MOD_ID, guild_id=GUILD_A,
        ),
        "b": await store.create_personality(
            name="Rival", system_prompt="B prompt.", created_by=7, guild_id=GUILD_B,
        ),
    }


def _bot(store: Storage) -> BBSBot:
    bot = object.__new__(BBSBot)
    bot.storage = store
    bot.cfg = SimpleNamespace(llm=SimpleNamespace(admin_user_ids=[OWNER_ID]))
    bot.emulation_state = {}
    return bot


def _interaction(user_id: int, guild_id: int | None, *, manage_roles: bool = True):
    perms = SimpleNamespace(administrator=False, manage_roles=manage_roles, manage_channels=False)
    user = SimpleNamespace(id=user_id, guild_permissions=perms)
    guild = SimpleNamespace(id=guild_id) if guild_id is not None else None
    return SimpleNamespace(user=user, guild=guild, guild_id=guild_id)


async def _prompt(store: Storage, pid: int) -> str:
    row = await store.get_personality(pid, include_deleted=True)
    return row[3]


async def _is_deleted(store: Storage, pid: int) -> bool:
    return await store.get_personality(pid) is None


# ---------------------------------------------------------------- storage


@pytest.mark.asyncio
async def test_update_requires_matching_owner_scope(store):
    ids = await _seed(store)

    # Guild A's scope cannot touch a global row or guild B's row by ID.
    assert not await store.update_personality(ids["global"], guild_id=GUILD_A, system_prompt="pwned")
    assert not await store.update_personality(ids["b"], guild_id=GUILD_A, system_prompt="pwned")
    assert await _prompt(store, ids["global"]) == "Global prompt."
    assert await _prompt(store, ids["b"]) == "B prompt."

    # The right scope works: guild A on its own row, global scope on global.
    assert await store.update_personality(ids["a"], guild_id=GUILD_A, system_prompt="A2")
    assert await store.update_personality(ids["global"], guild_id=None, system_prompt="G2")
    assert await _prompt(store, ids["a"]) == "A2"
    assert await _prompt(store, ids["global"]) == "G2"

    # Global scope (None) never matches a guild row.
    assert not await store.update_personality(ids["a"], guild_id=None, system_prompt="x")


@pytest.mark.asyncio
async def test_delete_and_restore_require_matching_owner_scope(store):
    ids = await _seed(store)

    assert not await store.delete_personality(ids["global"], guild_id=GUILD_A)
    assert not await store.delete_personality(ids["b"], guild_id=GUILD_A)
    assert not await _is_deleted(store, ids["global"])
    assert not await _is_deleted(store, ids["b"])

    assert await store.delete_personality(ids["b"], guild_id=GUILD_B)
    assert not await store.restore_personality(ids["b"], guild_id=GUILD_A)
    assert not await store.restore_personality(ids["b"], guild_id=None)
    assert await _is_deleted(store, ids["b"])
    assert await store.restore_personality(ids["b"], guild_id=GUILD_B)
    assert not await _is_deleted(store, ids["b"])


@pytest.mark.asyncio
async def test_find_for_write_never_falls_back_to_global_for_non_owner(store):
    ids = await _seed(store)

    assert await store.find_personality_for_write("Sysop", GUILD_A, include_global=False) is None
    assert await store.find_personality_for_write("Rival", GUILD_A, include_global=False) is None
    assert await store.find_personality_for_write("Sysop", None, include_global=False) is None

    profile, scope = await store.find_personality_for_write("helper", GUILD_A, include_global=False)
    assert (profile[0], scope) == (ids["a"], GUILD_A)

    profile, scope = await store.find_personality_for_write("Sysop", GUILD_A, include_global=True)
    assert (profile[0], scope) == (ids["global"], None)

    # Read lookups keep their global fallback unless asked not to.
    assert (await store.get_personality_by_name("Sysop", GUILD_A))[0] == ids["global"]
    assert await store.get_personality_by_name("Sysop", GUILD_A, include_global=False) is None


@pytest.mark.asyncio
async def test_copy_global_personality_to_guild(store):
    ids = await _seed(store)

    new_id = await store.copy_global_personality_to_guild(ids["global"], GUILD_A, MOD_ID)
    assert new_id is not None
    profile, scope = await store.find_personality_for_write("Sysop", GUILD_A, include_global=False)
    assert (profile[0], scope) == (new_id, GUILD_A)
    assert profile[2] == "Shared sysop" and profile[3] == "Global prompt."

    # Second copy collides with the server's copy; non-global sources refused.
    assert await store.copy_global_personality_to_guild(ids["global"], GUILD_A, MOD_ID) is None
    assert await store.copy_global_personality_to_guild(ids["b"], GUILD_A, MOD_ID) is None


# ---------------------------------------------------------------- bot


@pytest.mark.asyncio
async def test_guild_a_moderator_cannot_edit_global_or_guild_b(store):
    ids = await _seed(store)
    bot = _bot(store)
    mod_a = _interaction(MOD_ID, GUILD_A)

    assert bot._is_moderator(mod_a)
    assert not bot._can_manage_global_personalities(mod_a)
    assert await bot._find_writable_personality(mod_a, "Sysop") is None
    assert await bot._find_writable_personality(mod_a, "Rival") is None

    message, copy_source = await bot._personality_not_writable(mod_a, "Sysop", "edit")
    assert "not yours to edit" in message
    assert "only the bot owner" in message
    assert copy_source == ids["global"]

    message, copy_source = await bot._personality_not_writable(mod_a, "Rival", "edit")
    assert "not yours to edit" in message
    assert "Rival" in message and "B prompt" not in message
    assert copy_source is None


@pytest.mark.asyncio
async def test_guild_a_moderator_can_edit_guild_a(store):
    ids = await _seed(store)
    bot = _bot(store)
    mod_a = _interaction(MOD_ID, GUILD_A)

    profile, scope = await bot._find_writable_personality(mod_a, "Helper")
    assert (profile[0], scope) == (ids["a"], GUILD_A)
    assert await store.update_personality(profile[0], guild_id=scope, system_prompt="edited")
    assert await _prompt(store, ids["a"]) == "edited"


@pytest.mark.asyncio
async def test_owner_can_edit_global(store):
    ids = await _seed(store)
    bot = _bot(store)
    owner = _interaction(OWNER_ID, GUILD_A, manage_roles=False)

    assert bot._can_manage_global_personalities(owner)
    profile, scope = await bot._find_writable_personality(owner, "Sysop")
    assert (profile[0], scope) == (ids["global"], None)
    assert await store.update_personality(profile[0], guild_id=scope, system_prompt="owner edit")
    assert await _prompt(store, ids["global"]) == "owner edit"

    # From a DM too.
    profile, scope = await bot._find_writable_personality(_interaction(OWNER_ID, None), "Sysop")
    assert (profile[0], scope) == (ids["global"], None)


@pytest.mark.asyncio
async def test_owner_emulating_moderator_is_not_owner(store):
    await _seed(store)
    bot = _bot(store)
    bot.emulation_state = {OWNER_ID: {"mode": "moderator", "guild_id": GUILD_A}}
    owner = _interaction(OWNER_ID, GUILD_A)

    assert bot._is_moderator(owner)
    assert not bot._can_manage_global_personalities(owner)
    assert await bot._find_writable_personality(owner, "Sysop") is None


@pytest.mark.asyncio
async def test_delete_refuses_global_and_guild_b_allows_guild_a(store):
    ids = await _seed(store)
    bot = _bot(store)
    mod_a = _interaction(MOD_ID, GUILD_A)

    message = await bot._delete_personality_for(mod_a, "Sysop")
    assert "not yours to delete" in message
    assert not await _is_deleted(store, ids["global"])

    message = await bot._delete_personality_for(mod_a, "Rival")
    assert "not yours to delete" in message
    assert not await _is_deleted(store, ids["b"])

    message = await bot._delete_personality_for(mod_a, "Helper")
    assert message.startswith("✅")
    assert await _is_deleted(store, ids["a"])


@pytest.mark.asyncio
async def test_owner_can_delete_global(store):
    ids = await _seed(store)
    bot = _bot(store)

    message = await bot._delete_personality_for(_interaction(OWNER_ID, GUILD_A), "Sysop")
    assert message.startswith("✅")
    assert await _is_deleted(store, ids["global"])


@pytest.mark.asyncio
async def test_restore_refuses_global_and_guild_b_allows_guild_a(store):
    ids = await _seed(store)
    for pid, scope in ((ids["global"], None), (ids["a"], GUILD_A), (ids["b"], GUILD_B)):
        assert await store.delete_personality(pid, guild_id=scope)
    bot = _bot(store)
    mod_a = _interaction(MOD_ID, GUILD_A)

    for pid in (ids["global"], ids["b"]):
        message = await bot._restore_personality_for(mod_a, pid)
        assert "belongs to this server" in message
        assert "Sysop" not in message and "Rival" not in message
        assert await _is_deleted(store, pid)

    message = await bot._restore_personality_for(mod_a, ids["a"])
    assert message.startswith("✅")
    assert not await _is_deleted(store, ids["a"])

    # The owner can restore the global row, but not guild B's from guild A.
    owner = _interaction(OWNER_ID, GUILD_A)
    assert (await bot._restore_personality_for(owner, ids["global"])).startswith("✅")
    assert "belongs to this server" in await bot._restore_personality_for(owner, ids["b"])


@pytest.mark.asyncio
async def test_copy_button_gives_moderator_an_editable_server_copy(store):
    ids = await _seed(store)
    bot = _bot(store)
    mod_a = _interaction(MOD_ID, GUILD_A)

    message = await bot._copy_global_personality_for(mod_a, ids["global"])
    assert message.startswith("✅")
    profile, scope = await bot._find_writable_personality(mod_a, "Sysop")
    assert scope == GUILD_A and profile[0] != ids["global"]

    # A non-moderator pressing a stale button gets nothing.
    user_a = _interaction(77, GUILD_A, manage_roles=False)
    assert "Only moderators" in await bot._copy_global_personality_for(user_a, ids["global"])


# ------------------------------------------------- council review follow-ups


@pytest.mark.asyncio
async def test_update_refuses_soft_deleted_row(store):
    ids = await _seed(store)
    assert await store.delete_personality(ids["a"], guild_id=GUILD_A)
    assert not await store.update_personality(ids["a"], guild_id=GUILD_A, system_prompt="ghost")
    assert await _prompt(store, ids["a"]) == "A prompt."


@pytest.mark.asyncio
async def test_deleted_server_copy_points_to_restore_not_copy(store):
    ids = await _seed(store)
    bot = _bot(store)
    mod_a = _interaction(MOD_ID, GUILD_A)
    copy_id = await store.copy_global_personality_to_guild(ids["global"], GUILD_A, MOD_ID)
    assert await store.delete_personality(copy_id, guild_id=GUILD_A)

    message, copy_source = await bot._personality_not_writable(mod_a, "Sysop", "edit")
    assert copy_source is None
    assert f"personality_id:{copy_id}" in message


@pytest.mark.asyncio
async def test_llm_upgrade_scope_drops_shared_rows_for_moderator(store):
    ids = await _seed(store)
    bot = _bot(store)
    rows = await store.list_personalities_with_models(GUILD_A)
    assert {r[0] for r in rows} == {ids["global"], ids["a"]}

    kept, scopes, skipped = bot._personality_upgrade_scope(_interaction(MOD_ID, GUILD_A), rows)
    assert [r[0] for r in kept] == [ids["a"]]
    assert scopes == {ids["a"]: GUILD_A}
    assert skipped == 1

    kept, scopes, skipped = bot._personality_upgrade_scope(_interaction(OWNER_ID, GUILD_A), rows)
    assert scopes == {ids["a"]: GUILD_A, ids["global"]: None}
    assert skipped == 0


@pytest.mark.asyncio
async def test_copy_view_only_answers_the_requester():
    from unittest.mock import AsyncMock

    from app.discord_client import CopyGlobalPersonalityView

    view = CopyGlobalPersonalityView(client=None, source_id=1, requester_id=MOD_ID)
    other = SimpleNamespace(
        user=SimpleNamespace(id=MOD_ID + 1),
        response=SimpleNamespace(send_message=AsyncMock()),
    )
    assert await view.interaction_check(other) is False
    other.response.send_message.assert_awaited_once()
    assert await view.interaction_check(SimpleNamespace(user=SimpleNamespace(id=MOD_ID))) is True


@pytest.mark.asyncio
async def test_guild_import_update_leaves_global_row_alone(tmp_path):
    import importlib.util
    import json
    import sys
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "Scripts" / "import_personalities.py"
    spec = importlib.util.spec_from_file_location("import_personalities_130", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    db_path = str(tmp_path / "imp.sqlite3")
    s = Storage(db_path)
    await s.init()
    gid = await s.create_personality(name="Sysop", system_prompt="Global prompt.", created_by=1)
    await s.close_all_connections()

    src = tmp_path / "in.json"
    src.write_text(json.dumps({"name": "Sysop", "system_prompt": "Guild prompt."}), encoding="utf-8")
    await module.import_personalities(str(src), db_path=db_path, guild_id=GUILD_A, update_existing=True)

    s = Storage(db_path)
    await s.init()
    try:
        assert (await s.get_personality(gid))[3] == "Global prompt."
        own = await s.get_personality_by_name("Sysop", GUILD_A, include_global=False)
        assert own is not None and own[3] == "Guild prompt."
    finally:
        await s.close_all_connections()


@pytest.mark.asyncio
async def test_copy_button_acknowledges_before_database_work():
    from unittest.mock import AsyncMock

    from app.discord_client import CopyGlobalPersonalityView

    order: list[str] = []
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=MOD_ID),
        response=SimpleNamespace(defer=AsyncMock(side_effect=lambda *a, **k: order.append("defer"))),
        edit_original_response=AsyncMock(side_effect=lambda *a, **k: order.append("edit")),
    )

    async def fake_copy(_interaction, _source_id):
        order.append("copy")
        return "copied"

    client = SimpleNamespace(_copy_global_personality_for=fake_copy)
    view = CopyGlobalPersonalityView(client=client, source_id=1, requester_id=MOD_ID)
    await view.copy_btn.callback(interaction)

    assert order == ["defer", "copy", "edit"]
    assert interaction.edit_original_response.await_args.kwargs["content"] == "copied"
    assert all(item.disabled for item in view.children)


@pytest.mark.asyncio
async def test_copied_personality_is_what_be_selects_in_that_server(store):
    """Copy, edit, select: the server's copy wins over the shared row of the
    same name in that server (resolver from #129), and only there."""
    ids = await _seed(store)
    bot = _bot(store)
    mod_a = _interaction(MOD_ID, GUILD_A)

    assert (await bot._copy_global_personality_for(mod_a, ids["global"])).startswith("✅")
    profile, scope = await bot._find_writable_personality(mod_a, "Sysop")
    assert await store.update_personality(profile[0], guild_id=scope, system_prompt="Server A prompt.")

    picked = await store.resolve_personality_id("Sysop", GUILD_A)
    assert picked == profile[0]
    assert await store.get_personality_prompt(picked) == "Server A prompt."
    # Other servers and DMs still get the untouched shared row.
    assert await store.resolve_personality_id("Sysop", GUILD_B) == ids["global"]
    assert await store.resolve_personality_id("Sysop", None) == ids["global"]
    assert await _prompt(store, ids["global"]) == "Global prompt."


@pytest.mark.asyncio
async def test_deleted_server_copy_found_even_after_shared_row_renamed(store):
    ids = await _seed(store)
    bot = _bot(store)
    mod_a = _interaction(MOD_ID, GUILD_A)
    copy_id = await store.copy_global_personality_to_guild(ids["global"], GUILD_A, MOD_ID)
    assert await store.delete_personality(copy_id, guild_id=GUILD_A)
    assert await store.update_personality(ids["global"], guild_id=None, name="Sysop Classic")

    message, copy_source = await bot._personality_not_writable(mod_a, "Sysop", "edit")
    assert copy_source is None
    assert f"personality_id:{copy_id}" in message


@pytest.mark.asyncio
async def test_copy_checks_hold_in_the_insert_itself(store):
    ids = await _seed(store)
    # Destination: a case-variant name already in the server blocks the copy.
    await store.create_personality(name="SYSOP", system_prompt="x", created_by=MOD_ID, guild_id=GUILD_A)
    assert await store.copy_global_personality_to_guild(ids["global"], GUILD_A, MOD_ID) is None
    # Source: a soft-deleted shared row is not copied.
    assert await store.delete_personality(ids["global"], guild_id=None)
    assert await store.copy_global_personality_to_guild(ids["global"], GUILD_B, MOD_ID) is None
    assert await store.get_personality_by_name("Sysop", GUILD_B, include_global=False) is None


@pytest.mark.asyncio
async def test_copy_uses_python_case_rule_for_non_ascii_names(store):
    shared = await store.create_personality(name="Élan", system_prompt="g", created_by=OWNER_ID)
    await store.create_personality(name="élan", system_prompt="a", created_by=MOD_ID, guild_id=GUILD_A)
    # SQLite's LOWER() would treat these as different; /be's resolver does not.
    assert await store.copy_global_personality_to_guild(shared, GUILD_A, MOD_ID) is None
    assert await store.copy_global_personality_to_guild(shared, GUILD_B, MOD_ID) is not None


@pytest.mark.asyncio
async def test_copy_button_stays_usable_when_acknowledgement_fails():
    from unittest.mock import AsyncMock

    from app.discord_client import CopyGlobalPersonalityView

    copy = AsyncMock(return_value="copied")
    view = CopyGlobalPersonalityView(client=SimpleNamespace(_copy_global_personality_for=copy),
                                     source_id=1, requester_id=MOD_ID)
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=MOD_ID),
        response=SimpleNamespace(defer=AsyncMock(side_effect=RuntimeError("expired"))),
    )
    with pytest.raises(RuntimeError):
        await view.copy_btn.callback(interaction)
    copy.assert_not_awaited()
    assert not any(item.disabled for item in view.children)
    assert not view.is_finished()


@pytest.mark.asyncio
async def test_copy_button_reports_unconfirmed_copy_and_falls_back_to_followup():
    from unittest.mock import AsyncMock

    from app.discord_client import CopyGlobalPersonalityView

    view = CopyGlobalPersonalityView(
        client=SimpleNamespace(_copy_global_personality_for=AsyncMock(side_effect=RuntimeError("db"))),
        source_id=1, requester_id=MOD_ID,
    )
    followup = AsyncMock()
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=MOD_ID),
        response=SimpleNamespace(defer=AsyncMock()),
        edit_original_response=AsyncMock(side_effect=RuntimeError("gone")),
        followup=SimpleNamespace(send=followup),
    )
    await view.copy_btn.callback(interaction)
    sent = followup.await_args.args[0]
    assert "Couldn't confirm the copy" in sent


@pytest.mark.asyncio
async def test_import_counts_refused_update_as_error_not_update(tmp_path, monkeypatch, capsys):
    import importlib.util
    import json
    import sys
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "Scripts" / "import_personalities.py"
    spec = importlib.util.spec_from_file_location("import_personalities_130b", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    db_path = str(tmp_path / "imp2.sqlite3")
    s = Storage(db_path)
    await s.init()
    await s.create_personality(name="Sysop", system_prompt="Old.", created_by=1)
    await s.close_all_connections()

    async def refused(self, personality_id, **kwargs):
        return False  # as if the row was soft-deleted after the lookup

    monkeypatch.setattr(Storage, "update_personality", refused)
    src = tmp_path / "in2.json"
    src.write_text(json.dumps({"name": "Sysop", "system_prompt": "New."}), encoding="utf-8")
    await module.import_personalities(str(src), db_path=db_path, update_existing=True)

    out = capsys.readouterr().out
    assert "Not updated 'Sysop'" in out
    assert "🔄 Updated" not in out
    assert "Errors:   1" in out


# ------------------------------------------ security council, follow-up PR


@pytest.mark.asyncio
async def test_copy_button_double_click_runs_one_copy():
    """A second click during the first acknowledgement must not run a second
    copy, whose "already exists" reply would overwrite the success."""
    import asyncio
    from unittest.mock import AsyncMock

    from app.discord_client import CopyGlobalPersonalityView

    release = asyncio.Event()

    async def slow_defer(*_a, **_k):
        await release.wait()

    copy = AsyncMock(return_value="copied")
    view = CopyGlobalPersonalityView(client=SimpleNamespace(_copy_global_personality_for=copy),
                                     source_id=1, requester_id=MOD_ID)
    first = SimpleNamespace(
        user=SimpleNamespace(id=MOD_ID),
        response=SimpleNamespace(defer=AsyncMock(side_effect=slow_defer)),
        edit_original_response=AsyncMock(),
    )
    second = SimpleNamespace(
        user=SimpleNamespace(id=MOD_ID),
        response=SimpleNamespace(defer=AsyncMock()),
        edit_original_response=AsyncMock(),
    )
    task = asyncio.create_task(view.copy_btn.callback(first))
    await asyncio.sleep(0)  # first click is now waiting on its acknowledgement
    await view.copy_btn.callback(second)
    release.set()
    await task

    copy.assert_awaited_once()
    second.response.defer.assert_awaited_once()
    second.edit_original_response.assert_not_awaited()
    assert first.edit_original_response.await_args.kwargs["content"] == "copied"


@pytest.mark.asyncio
async def test_copy_button_retry_works_after_failed_acknowledgement():
    from unittest.mock import AsyncMock

    from app.discord_client import CopyGlobalPersonalityView

    copy = AsyncMock(return_value="copied")
    view = CopyGlobalPersonalityView(client=SimpleNamespace(_copy_global_personality_for=copy),
                                     source_id=1, requester_id=MOD_ID)
    failed = SimpleNamespace(
        user=SimpleNamespace(id=MOD_ID),
        response=SimpleNamespace(defer=AsyncMock(side_effect=RuntimeError("expired"))),
    )
    with pytest.raises(RuntimeError):
        await view.copy_btn.callback(failed)
    retry = SimpleNamespace(
        user=SimpleNamespace(id=MOD_ID),
        response=SimpleNamespace(defer=AsyncMock()),
        edit_original_response=AsyncMock(),
    )
    await view.copy_btn.callback(retry)
    copy.assert_awaited_once()


@pytest.mark.asyncio
async def test_copy_read_back_failure_reports_success_without_id_argument(store, monkeypatch):
    ids = await _seed(store)
    bot = _bot(store)

    async def broken(*_a, **_k):
        raise RuntimeError("read-back failed")

    monkeypatch.setattr(store, "get_personality", broken)
    message = await bot._copy_global_personality_for(_interaction(MOD_ID, GUILD_A), ids["global"])
    assert message.startswith("✅")
    # /personality edit matches names only, so "#<id>" would be a dead end.
    assert "personality:#" not in message
    assert "same name" in message


@pytest.mark.asyncio
async def test_edit_finds_own_non_ascii_case_variant_before_shared(store):
    """Global 'Élan' plus this server's 'élan': editing 'Élan' reaches the
    server's row (the one /be selects), not a copy offer that can't succeed."""
    await store.create_personality(name="Élan", system_prompt="g", created_by=OWNER_ID)
    own = await store.create_personality(name="élan", system_prompt="a", created_by=MOD_ID,
                                         guild_id=GUILD_A)
    bot = _bot(store)
    mod_a = _interaction(MOD_ID, GUILD_A)

    profile, scope = await bot._find_writable_personality(mod_a, "Élan")
    assert profile[0] == own and scope == GUILD_A

    # Soft-deleted, the server's row is still what the refusal points to.
    assert await store.delete_personality(own, guild_id=GUILD_A)
    message, copy_source = await bot._personality_not_writable(mod_a, "Élan", "edit")
    assert "/personality restore" in message and copy_source is None


@pytest.mark.asyncio
async def test_name_lookup_prefers_exact_case_on_a_tie(store):
    upper = await store.create_personality(name="Élan", system_prompt="1", created_by=MOD_ID,
                                           guild_id=GUILD_A)
    lower = await store.create_personality(name="élan", system_prompt="2", created_by=MOD_ID,
                                           guild_id=GUILD_A)
    assert (await store.get_personality_by_name("élan", GUILD_A))[0] == lower
    assert (await store.get_personality_by_name("Élan", GUILD_A))[0] == upper
    assert (await store.get_personality_by_name("ÉLAN", GUILD_A))[0] == upper  # oldest


@pytest.mark.asyncio
async def test_be_and_edit_pick_the_same_row_on_a_case_tie(store):
    """With 'Sysop' and 'sysop' in one server, the row /be selects is the row
    /personality edit changes, for every spelling."""
    await store.create_personality(name="Sysop", system_prompt="1", created_by=MOD_ID,
                                   guild_id=GUILD_A)
    await store.create_personality(name="sysop", system_prompt="2", created_by=MOD_ID,
                                   guild_id=GUILD_A)
    bot = _bot(store)
    mod_a = _interaction(MOD_ID, GUILD_A)
    for spelling in ("Sysop", "sysop", "SYSOP"):
        profile, _scope = await bot._find_writable_personality(mod_a, spelling)
        assert await store.resolve_personality_id(spelling, GUILD_A) == profile[0], spelling
