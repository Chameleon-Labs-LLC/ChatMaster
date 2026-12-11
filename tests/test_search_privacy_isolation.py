"""Privacy isolation tests for stored-message search (P0: tenant/user isolation).

Covers two users, two guilds, a DM, a private channel, and deliberately
colliding search terms. Stored search must never disclose another user's
messages, another guild's messages, or DM content, and must respect a
channel allowlist (private-channel membership).
"""
import pytest

from app.channel_search import ChannelSearchManager, SearchRequest
from app.storage import Storage

ALICE = 1
BOB = 2
GUILD_A = 100
GUILD_B = 200
DM_SCOPE = 0
PUBLIC_CHANNEL = 1000
PRIVATE_CHANNEL = 1001
GUILD_B_CHANNEL = 2000
DM_CHANNEL = 3000


async def _seed_storage(tmp_path) -> Storage:
    store = Storage(str(tmp_path / "test.sqlite3"))
    await store.init()

    # Guild A, public channel: both users mention "zebra" (colliding term)
    await store.log_llm_message(
        None, ALICE, GUILD_A, PUBLIC_CHANNEL, "user",
        "the zebra project deadline is Friday",
    )
    await store.log_llm_message(
        None, BOB, GUILD_A, PUBLIC_CHANNEL, "user",
        "zebra password is hunter2",
    )
    # Guild A, private channel: Bob's private conversation
    await store.log_llm_message(
        None, BOB, GUILD_A, PRIVATE_CHANNEL, "user",
        "zebra private channel plans",
    )
    # Guild B: Alice's conversation in another guild
    await store.log_llm_message(
        None, ALICE, GUILD_B, GUILD_B_CHANNEL, "user",
        "zebra migration notes for guild B",
    )
    # DM: Alice's direct-message conversation
    await store.log_llm_message(
        None, ALICE, DM_SCOPE, DM_CHANNEL, "user",
        "zebra secret dm note",
    )
    return store


@pytest.mark.asyncio
async def test_fts_search_is_scoped_to_requesting_user(tmp_path):
    store = await _seed_storage(tmp_path)

    rows = await store.search_messages_fts(
        user_id=ALICE, query="zebra", scope_id=GUILD_A
    )
    contents = [r[3] for r in rows]
    assert contents == ["the zebra project deadline is Friday"]
    assert all("hunter2" not in c for c in contents)


@pytest.mark.asyncio
async def test_fts_search_never_widens_scope_implicitly(tmp_path):
    store = await _seed_storage(tmp_path)

    # "migration" exists only in guild B; a guild-A search must not find it
    rows = await store.search_messages_fts(
        user_id=ALICE, query="migration", scope_id=GUILD_A
    )
    assert rows == []


@pytest.mark.asyncio
async def test_fts_search_does_not_leak_dm_content_into_guild(tmp_path):
    store = await _seed_storage(tmp_path)

    # "secret" exists only in Alice's DM; a guild search must not find it
    rows = await store.search_messages_fts(
        user_id=ALICE, query="secret", scope_id=GUILD_A  # gitleaks:allow (test string)
    )
    assert rows == []


@pytest.mark.asyncio
async def test_fts_cross_scope_requires_explicit_opt_in_and_user_id(tmp_path):
    store = await _seed_storage(tmp_path)

    # Without a concrete user_id the cross-scope widening never runs
    rows = await store.search_messages_fts(
        user_id=None, query="migration", scope_id=GUILD_A,
        allow_cross_scope=True,
    )
    assert rows == []

    # With explicit opt-in and a user_id, widening stays limited to that user
    rows = await store.search_messages_fts(
        user_id=ALICE, query="migration", scope_id=GUILD_A,
        allow_cross_scope=True,
    )
    assert [r[3] for r in rows] == ["zebra migration notes for guild B"]

    # Even opted-in, another user's content is never returned
    rows = await store.search_messages_fts(
        user_id=ALICE, query="hunter2", scope_id=GUILD_A,
        allow_cross_scope=True,
    )
    assert rows == []


@pytest.mark.asyncio
async def test_fts_channel_allowlist_filters_results(tmp_path):
    store = await _seed_storage(tmp_path)

    rows = await store.search_messages_fts(
        user_id=BOB, query="zebra", scope_id=GUILD_A,
        channel_ids=[PUBLIC_CHANNEL],
    )
    assert [r[3] for r in rows] == ["zebra password is hunter2"]

    # Empty allowlist means no readable channels: nothing may be returned
    rows = await store.search_messages_fts(
        user_id=BOB, query="zebra", scope_id=GUILD_A,
        channel_ids=[],
    )
    assert rows == []


@pytest.mark.asyncio
async def test_search_stored_returns_only_requesters_guild_messages(tmp_path):
    store = await _seed_storage(tmp_path)
    manager = ChannelSearchManager(storage=store)
    request = SearchRequest(query="zebra", source="stored")

    alice_results = await manager.search_stored(
        user_id=ALICE, scope_id=GUILD_A, request=request
    )
    alice_contents = [r.content for r in alice_results]
    assert alice_contents == ["the zebra project deadline is Friday"]
    # No cross-user, cross-guild, or DM leakage
    assert all("hunter2" not in c for c in alice_contents)
    assert all("guild B" not in c for c in alice_contents)
    assert all("dm note" not in c for c in alice_contents)

    bob_results = await manager.search_stored(
        user_id=BOB, scope_id=GUILD_A, request=request
    )
    bob_contents = {r.content for r in bob_results}
    assert bob_contents == {
        "zebra password is hunter2",
        "zebra private channel plans",
    }


@pytest.mark.asyncio
async def test_search_stored_respects_channel_allowlist(tmp_path):
    store = await _seed_storage(tmp_path)
    manager = ChannelSearchManager(storage=store)
    request = SearchRequest(query="zebra", source="stored")

    # Bob no longer a member of the private channel: allowlist excludes it
    results = await manager.search_stored(
        user_id=BOB, scope_id=GUILD_A, request=request,
        channel_ids=[PUBLIC_CHANNEL],
    )
    assert [r.content for r in results] == ["zebra password is hunter2"]


class _FakePerms:
    def __init__(self, read: bool):
        self.read_messages = read
        self.read_message_history = read


class _FakeChannel:
    def __init__(self, channel_id: int, readable: bool):
        self.id = channel_id
        self._readable = readable

    def permissions_for(self, _user):
        return _FakePerms(self._readable)


class _FakeGuild:
    def __init__(self, guild_id: int, channels):
        self.id = guild_id
        self.text_channels = channels
        self.voice_channels = []
        self.threads = []


class _FakeMember:
    def __init__(self, user_id: int):
        self.id = user_id


@pytest.mark.asyncio
async def test_combined_search_filters_stored_results_by_readable_channels(tmp_path):
    store = await _seed_storage(tmp_path)
    manager = ChannelSearchManager(storage=store)
    request = SearchRequest(query="zebra", source="stored")

    guild = _FakeGuild(GUILD_A, [
        _FakeChannel(PUBLIC_CHANNEL, readable=True),
        _FakeChannel(PRIVATE_CHANNEL, readable=False),
    ])
    results = await manager.combined_search(
        guild=guild,
        user=_FakeMember(BOB),
        request=request,
        current_channel=_FakeChannel(PUBLIC_CHANNEL, readable=True),
    )
    contents = [r.content for r in results]
    assert contents == ["zebra password is hunter2"]

    # When the requester can read the private channel, their own private
    # conversation is searchable again
    guild_all = _FakeGuild(GUILD_A, [
        _FakeChannel(PUBLIC_CHANNEL, readable=True),
        _FakeChannel(PRIVATE_CHANNEL, readable=True),
    ])
    results = await manager.combined_search(
        guild=guild_all,
        user=_FakeMember(BOB),
        request=request,
        current_channel=_FakeChannel(PUBLIC_CHANNEL, readable=True),
    )
    assert {r.content for r in results} == {
        "zebra password is hunter2",
        "zebra private channel plans",
    }


@pytest.mark.asyncio
async def test_llm_messages_range_scope_filter(tmp_path):
    """get_llm_messages_for_user_range filters by scope in SQL, so guild
    moderators get up to `limit` in-guild rows regardless of the target
    user's activity in other guilds or DMs."""
    store = await _seed_storage(tmp_path)
    try:
        rows = await store.get_llm_messages_for_user_range(
            ALICE, None, None, limit=10, scope_id=GUILD_A
        )
        assert rows, "expected Alice's guild-A messages"
        assert all(r[2] == GUILD_A for r in rows)

        rows_b = await store.get_llm_messages_for_user_range(
            ALICE, None, None, limit=10, scope_id=GUILD_B
        )
        assert {r[2] for r in rows_b} == {GUILD_B}

        # No scope filter (cross-scope/admin path) still returns everything
        rows_all = await store.get_llm_messages_for_user_range(
            ALICE, None, None, limit=10
        )
        assert {r[2] for r in rows_all} == {GUILD_A, GUILD_B, DM_SCOPE}
    finally:
        await store.close_all_connections()
