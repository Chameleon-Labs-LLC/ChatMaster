"""PR #132 review round 36: the membership request after a rate-limited
proof, transient identity failures behind a visibility backoff, shared
checkouts by actual path, private lookups without an id, case-insensitive
repository lookups, and what /repo remove reports about the clone.

Covers:
- a refresh of an unresolved row whose anonymous public-content proof ends
  on a stop status (429, failed request) sends no membership request: the
  row stays restricted with no id and no cleanup, its identity deferred,
  and the stop status is returned for the heal pass
- an unverified row whose commit membership check failed transiently is
  not skipped by the definite visibility backoff: the heal re-checks it and
  counts it in retry_later, without granting or marking it public
- remove_repository keeps a checkout only when another row uses the same
  checkout path, and returns what happened to the clone
- an authenticated "private" answer without a valid numeric id leaves the
  row unverified (transient failure), so the heal retries it
- get_repository_by_url falls back to one case-insensitive match in the
  same guild, and refuses to guess between several
- /repo remove reports the clone's actual disposition; /repo index wakes
  the heal for a row it leaves unsettled and not for a settled one
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import app.repo_knowledge as rk
from tests import test_repo_visibility_review as _review
from tests.test_repo_visibility_review import (
    NAME,
    OWNER,
    URL,
    _insert_repo,
    _row,
    _scripted,
)

# The shared fixtures, bound by assignment so pytest finds them here.
auth_db = _review.auth_db
knowledge = _review.knowledge
no_token = _review.no_token
server_token = _review.server_token

TRANSIENT = {"at": "2026-12-08T00:00:00+00:00", "status": 503, "definite": False,
             "reason": "commit membership check returned HTTP 503"}


@pytest.fixture(autouse=True)
def _fresh_clone_lock(monkeypatch):
    """A fresh clone lock per test (see round 33)."""
    monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), asyncio.Lock())


def _unresolved_meta(**extra):
    return {"private": True, "visibility_verified": True,
            rk.IDENTITY_UNRESOLVED_KEY: dict(TRANSIENT), **extra}


# --- 1. no membership request after a rate-limited proof --------------------


class TestProofStopSkipsMembership:
    @pytest.mark.parametrize("proof_status", [429, 0])
    async def test_tokenless_unresolved_row_skips_the_membership_request(
            self, auth_db, knowledge, no_token, proof_status):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps(_unresolved_meta()))
        # Tokenless: the anonymous view says public with id 77...
        knowledge._get_repo_json, _ = _scripted([({"private": False, "id": 77}, 200)])
        # ...but the anonymous commit proof is rate-limited (or fails)
        knowledge._get_commit_json = AsyncMock(return_value=(None, proof_status))
        knowledge._commit_in_repository = AsyncMock(
            side_effect=AssertionError("no membership request after a stop status"))
        knowledge._clear_before_public = AsyncMock(
            side_effect=AssertionError("no cleanup for a deferred identity"))
        updated, status = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert status == proof_status  # kept for the heal pass
        knowledge._commit_in_repository.assert_not_awaited()
        is_private, level, meta, _ = await _row(auth_db, repo_id)
        assert (is_private, level) == (1, "private_filtered")
        assert "id" not in meta
        assert rk.IDENTITY_CLEANUP_PENDING_KEY not in meta
        record = meta[rk.IDENTITY_UNRESOLVED_KEY]
        assert record["status"] == proof_status and record["definite"] is False
        assert not rk.RepositoryKnowledge._heal_settled(meta)
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1") is False

    async def test_heal_stops_on_the_proof_status(self, auth_db, knowledge, no_token):
        first = await _insert_repo(auth_db, URL, OWNER, NAME,
                                   metadata_json=json.dumps(_unresolved_meta()))
        await _insert_repo(auth_db, "https://github.com/o/b", "o", "b",
                           metadata_json=json.dumps({"id": 5}))
        knowledge._get_repo_json, calls = _scripted([({"private": False, "id": 77}, 200)])
        knowledge._get_commit_json = AsyncMock(return_value=(None, 429))
        knowledge._commit_in_repository = AsyncMock(side_effect=AssertionError("no request"))
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["stopped_on"] == 429
        assert len(calls) == 1  # the second row waits for the next pass
        _, _, meta, _ = await _row(auth_db, first)
        assert "id" not in meta

    async def test_definite_proof_failure_still_runs_the_membership_check(
            self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps(_unresolved_meta()))
        knowledge._get_repo_json, _ = _scripted([({"private": False, "id": 77}, 200)])
        knowledge._get_commit_json = AsyncMock(return_value=(None, 404))
        knowledge._commit_in_repository = AsyncMock(return_value=(False, dict(TRANSIENT)))
        await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        knowledge._commit_in_repository.assert_awaited_once()


# --- 2. a transient identity failure is not backed off ----------------------


def _recent_definite():
    return {"at": rk.now_iso(), "status": 404, "definite": True,
            "reason": "indexed commit is not publicly reachable (HTTP 404)"}


class TestTransientIdentityNotBackedOff:
    def test_backoff_predicate(self):
        backoff = rk.RepositoryKnowledge._heal_backoff
        unverified = {"private": True, "visibility_verified": False,
                      "visibility_check_failed": _recent_definite()}
        assert backoff(unverified, 3600) is True
        assert backoff({**unverified, rk.IDENTITY_UNRESOLVED_KEY: dict(TRANSIENT)},
                       3600) is False
        definite = dict(TRANSIENT, status=404, definite=True, at=rk.now_iso())
        assert backoff({**unverified, rk.IDENTITY_UNRESOLVED_KEY: definite}, 3600) is True
        # Verified rows keep their own rule (the identity record)
        verified = {"visibility_verified": True, rk.IDENTITY_UNRESOLVED_KEY: definite}
        assert backoff(verified, 3600) is True
        assert backoff({**verified, rk.IDENTITY_UNRESOLVED_KEY: dict(TRANSIENT)},
                       3600) is False

    async def test_heal_rechecks_and_counts_it_without_granting(
            self, auth_db, knowledge, server_token):
        meta = {"private": True, "visibility_verified": False,
                "visibility_check_failed": _recent_definite(),
                rk.IDENTITY_UNRESOLVED_KEY: dict(TRANSIENT)}
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(meta))
        # Token and anonymous lookups agree on a public id 77, but the
        # indexed commit is not public (404) and the membership check fails
        # transiently again
        knowledge._get_repo_json, _ = _scripted([({"private": False, "id": 77}, 200)] * 2)
        knowledge._get_commit_json = AsyncMock(return_value=(None, 404))
        knowledge._commit_in_repository = AsyncMock(return_value=(False, dict(TRANSIENT)))
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["skipped_recent"] == 0
        assert summary["checked"] == 1 and summary["retry_later"] == 1
        knowledge._commit_in_repository.assert_awaited_once()
        is_private, level, after, _ = await _row(auth_db, repo_id)
        assert (is_private, level) == (1, "private_filtered")
        assert after["visibility_verified"] is False and "id" not in after
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1") is False

    async def test_without_an_identity_record_the_backoff_holds(
            self, auth_db, knowledge, server_token):
        meta = {"private": True, "visibility_verified": False,
                "visibility_check_failed": _recent_definite()}
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(meta))
        knowledge.refresh_visibility = AsyncMock(side_effect=AssertionError("backed off"))
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["skipped_recent"] == 1 and summary["checked"] == 0


# --- 3/6. shared checkouts by actual path, and the clone outcome ------------


class TestRemoveByCheckoutPath:
    async def test_outcomes(self, auth_db, knowledge):
        mine = await _insert_repo(auth_db, URL, OWNER, NAME)
        theirs = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id="2")
        clone = knowledge._safe_clone_path(OWNER, NAME)
        clone.mkdir(parents=True)
        assert await knowledge.remove_repository(mine) == rk.CLONE_SHARED
        assert clone.exists()
        assert await knowledge.remove_repository(theirs) == rk.CLONE_DELETED
        assert not clone.exists()
        assert await knowledge.remove_repository(theirs) is None  # already gone
        third = await _insert_repo(auth_db, URL, OWNER, NAME)
        assert await knowledge.remove_repository(third) == rk.CLONE_ABSENT
        fourth = await _insert_repo(auth_db, URL, OWNER, NAME)
        clone.mkdir(parents=True)
        assert await knowledge.remove_repository(fourth, delete_clone=False) == rk.CLONE_PRESERVED
        assert clone.exists()

    async def test_case_variant_row_does_not_keep_a_separate_checkout(
            self, auth_db, knowledge, monkeypatch):
        # A case-sensitive filesystem: each spelling is its own checkout
        monkeypatch.setattr(rk, "_same_checkout", lambda a, b: str(a) == str(b))
        mine = await _insert_repo(auth_db, URL, OWNER, NAME)
        await _insert_repo(auth_db, URL.lower(), OWNER.lower(), NAME.lower(), guild_id="2")
        clone = knowledge._safe_clone_path(OWNER, NAME)
        clone.mkdir(parents=True)
        assert await knowledge.remove_repository(mine) == rk.CLONE_DELETED
        assert not clone.exists()

    async def test_case_variant_on_this_filesystem(self, auth_db, knowledge):
        mine = await _insert_repo(auth_db, URL, OWNER, NAME)
        await _insert_repo(auth_db, URL.lower(), OWNER.lower(), NAME.lower(), guild_id="2")
        clone = knowledge._safe_clone_path(OWNER, NAME)
        other = knowledge._safe_clone_path(OWNER.lower(), NAME.lower())
        clone.mkdir(parents=True)
        other.mkdir(parents=True, exist_ok=True)
        # Filesystem identity, independent of the helper remove_repository
        # uses (#132 review)
        shared = clone.samefile(other)
        outcome = await knowledge.remove_repository(mine)
        if shared:  # a case-insensitive filesystem: one checkout
            assert outcome == rk.CLONE_SHARED and clone.exists()
        else:
            assert outcome == rk.CLONE_DELETED and not clone.exists() and other.exists()


# --- 4. a private answer without an id is not settled -----------------------


class TestPrivateWithoutId:
    @pytest.mark.parametrize("body", [{"private": True}, {"private": True, "id": "7"},
                                      {"private": True, "id": True}])
    async def test_metadata_is_unverified(self, knowledge, server_token, body):
        knowledge._get_repo_json, calls = _scripted([(body, 200)])
        meta, status = await knowledge._fetch_repo_metadata_with_status(
            OWNER, NAME, use_cache=False)
        assert meta["visibility_verified"] is False and meta["private"] is True
        assert status == 200 and len(calls) == 1

    async def test_refresh_leaves_it_for_the_heal(self, auth_db, knowledge, server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        knowledge._get_repo_json, _ = _scripted([({"private": True}, 200)])
        updated, status = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert status == 200
        meta = updated.metadata
        assert meta["visibility_verified"] is False and "id" not in meta
        assert meta["visibility_check_failed"]["definite"] is False
        assert rk.needs_visibility_heal(meta)
        assert not rk.RepositoryKnowledge._heal_backoff(meta, 24 * 3600)
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1") is False

    async def test_heal_retries_it_and_goes_on(self, auth_db, knowledge, server_token):
        await _insert_repo(auth_db, URL, OWNER, NAME)
        await _insert_repo(auth_db, "https://github.com/o/b", "o", "b")
        knowledge._get_repo_json, calls = _scripted(
            [({"private": True}, 200), ({"private": True, "id": 5}, 200)])
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["stopped_on"] is None
        assert summary["checked"] == 2 and summary["retry_later"] == 1
        assert len(calls) == 2


# --- 5. case-insensitive lookup by URL ---------------------------------------


class TestLookupIgnoresCase:
    async def test_other_spelling_finds_the_row_in_the_same_guild(self, auth_db):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id="1")
        for given in (f"{OWNER.lower()}/{NAME.lower()}", URL.upper().replace("HTTPS://GITHUB.COM",
                                                                             "https://github.com")):
            info = await auth_db.get_repository_by_url(given, "1")
            assert info is not None and info["id"] == repo_id
        assert await auth_db.get_repository_by_url(f"{OWNER.lower()}/{NAME.lower()}", "2") is None

    async def test_several_case_variants_are_not_guessed(self, auth_db):
        exact = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id="1")
        lower = await _insert_repo(auth_db, URL.lower(), OWNER.lower(), NAME.lower(),
                                   guild_id="1")
        assert await auth_db.get_repository_by_url(f"{OWNER.upper()}/{NAME.upper()}", "1") is None
        # The exact stored spelling still finds each row
        assert (await auth_db.get_repository_by_url(URL, "1"))["id"] == exact
        assert (await auth_db.get_repository_by_url(URL.lower(), "1"))["id"] == lower

    async def test_other_guilds_variant_does_not_count(self, auth_db):
        mine = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id="1")
        await _insert_repo(auth_db, URL.lower(), OWNER.lower(), NAME.lower(), guild_id="2")
        info = await auth_db.get_repository_by_url(f"{OWNER.upper()}/{NAME.upper()}", "1")
        assert info is not None and info["id"] == mine


# --- 6/13. the /repo command boundary ---------------------------------------


_REPO_COMMANDS: dict = {}
_HARVEST_BOT = None


async def _repo_commands():
    """Build the /repo command group once by running BBSBot.setup_hook on a
    bare bot with a recording command tree (stopped at the first sync), and
    return its subcommands by name. The callbacks close over that bot, so a
    test sets the attributes they use (storage, _wake_repo_visibility_heal)."""
    global _HARVEST_BOT
    if _REPO_COMMANDS:
        return _HARVEST_BOT, _REPO_COMMANDS
    from discord import app_commands

    import app.llm_models as llm_models
    import app.model_registry as model_registry
    from app.discord_client import BBSBot

    class _Stop(Exception):
        pass

    class _Tree:
        def __init__(self):
            self.added = []

        def add_command(self, command, guild=None):
            self.added.append(command)

        async def sync(self, *args, **kwargs):
            raise _Stop()

        def command(self, *args, **kwargs):
            keep = {k: v for k, v in kwargs.items() if k in ("name", "description")}
            return app_commands.command(**keep)

        def __getattr__(self, name):
            return MagicMock()

    saved = (llm_models.ensure_loaded, model_registry.get_registry)
    llm_models.ensure_loaded = lambda: None
    model_registry.get_registry = lambda: None
    try:
        bot = object.__new__(BBSBot)
        tree = _Tree()
        bot._BotBase__tree = tree
        bot.cfg = MagicMock()
        bot.cfg.discord.command_scope = "global"
        bot.cfg.discord.guild_id = None
        bot.cfg.llm.admin_user_ids = []
        bot.llm_client = None
        try:
            await bot.setup_hook()
        except _Stop:
            pass
    finally:
        llm_models.ensure_loaded, model_registry.get_registry = saved
    group = next(c for c in tree.added if getattr(c, "name", None) == "repo")
    _REPO_COMMANDS.update({c.name: c for c in group.commands})
    _HARVEST_BOT = bot
    return bot, _REPO_COMMANDS


def _interaction():
    perms = SimpleNamespace(administrator=True, manage_roles=True, manage_channels=True)
    return SimpleNamespace(
        user=SimpleNamespace(id=1, guild_permissions=perms),
        guild=SimpleNamespace(id=1),
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def _field(embed, name):
    return next(f.value for f in embed.fields if f.name == name)


class TestRepoRemoveReportsTheClone:
    @pytest.mark.parametrize("outcome, expected, absent", [
        (rk.CLONE_SHARED, "another server still indexes", "Deleted"),
        (rk.CLONE_DELETED, "Deleted from disk", "Kept"),
        (rk.CLONE_FAILED, "Could not be deleted", "Deleted from disk"),
        (rk.CLONE_ABSENT, "No local clone", "Deleted from disk"),
        (rk.CLONE_PRESERVED, "Preserved on disk", "Deleted"),
    ])
    async def test_reports_the_actual_outcome(self, outcome, expected, absent):
        bot, commands = await _repo_commands()
        remove = AsyncMock(return_value=outcome)
        bot.storage = SimpleNamespace(
            get_repository_by_url=AsyncMock(return_value={
                "id": 3, "repo_owner": OWNER, "repo_name": NAME}),
            get_repo_knowledge=AsyncMock(return_value=SimpleNamespace(
                remove_repository=remove)),
        )
        interaction = _interaction()
        delete_clone = outcome != rk.CLONE_PRESERVED
        await commands["remove"].callback(interaction, repo_url=f"{OWNER}/{NAME}",
                                          delete_clone=delete_clone)
        # The callback forwards the row's id and the option as given (the
        # preserved case passes delete_clone=False), whatever the mock
        # returns (#132 review).
        remove.assert_awaited_once()
        args, kwargs = remove.await_args
        # Bound against the real method's signature: a call it would reject
        # (extra or duplicated arguments) fails here (#132 review).
        import inspect
        call = inspect.signature(rk.RepositoryKnowledge.remove_repository).bind(
            None, *args, **kwargs)
        bound = {k: v for k, v in call.arguments.items() if k != "self"}
        assert bound == {"repo_id": 3, "delete_clone": delete_clone}
        assert bound["delete_clone"] is delete_clone
        embed = interaction.followup.send.await_args.kwargs["embed"]
        status = _field(embed, "Clone Status")
        assert expected in status and absent not in status
        assert "Removed" in embed.description


def _assert_index_target(index, interaction):
    """The index call, bound against the real signature, targets the
    requested repository in the interaction's guild (#132 review)."""
    import inspect
    args, kwargs = index.await_args
    bound = inspect.signature(rk.RepositoryKnowledge.index_repository).bind(
        None, *args, **kwargs).arguments
    assert bound["repo_url"] == f"{OWNER}/{NAME}"
    assert bound["guild_id"] == str(interaction.guild.id)


class TestRepoIndexWakesTheHeal:
    def _repo_info(self, metadata):
        return SimpleNamespace(
            repo_owner=OWNER, repo_name=NAME, repo_url=URL, indexing_mode="full",
            file_count=1, symbol_count=1, is_private=True,
            access_level="private_filtered", metadata=metadata, commit_sha="deadbeef" * 5,
        )

    @pytest.mark.parametrize("metadata, wakes", [
        (_unresolved_meta(), True),  # transient unresolved identity
        ({"private": True, "visibility_verified": True, "id": 77}, False),  # settled
    ])
    async def test_wake_follows_the_indexed_row(self, metadata, wakes):
        bot, commands = await _repo_commands()
        index = AsyncMock(return_value=self._repo_info(metadata))
        bot.storage = SimpleNamespace(get_repo_knowledge=AsyncMock(
            return_value=SimpleNamespace(index_repository=index)))
        bot._wake_repo_visibility_heal = MagicMock()
        interaction = _interaction()
        await commands["index"].callback(interaction, repo_url=f"{OWNER}/{NAME}")
        index.assert_awaited_once()
        _assert_index_target(index, interaction)
        interaction.followup.send.assert_awaited_once()
        assert "embed" in interaction.followup.send.await_args.kwargs
        assert bot._wake_repo_visibility_heal.called is wakes

    @pytest.mark.parametrize("extra, reclone", [({"rebuild": True}, True), ({}, False)])
    async def test_rebuild_option_is_forwarded(self, extra, reclone):
        # Through the registered callback, not the source text: rebuild:True
        # re-clones, and an omitted option does not (#132 review).
        bot, commands = await _repo_commands()
        # The option Discord shows: an optional boolean named "rebuild", the
        # name the help and the rebuild guidance use (#132 review).
        import discord
        options = {p.display_name: p for p in commands["index"].parameters}
        assert "rebuild" in options
        assert options["rebuild"].type is discord.AppCommandOptionType.boolean
        assert options["rebuild"].required is False
        index = AsyncMock(return_value=self._repo_info(
            {"private": True, "visibility_verified": True, "id": 77}))
        bot.storage = SimpleNamespace(get_repo_knowledge=AsyncMock(
            return_value=SimpleNamespace(index_repository=index)))
        bot._wake_repo_visibility_heal = MagicMock()
        interaction = _interaction()
        await commands["index"].callback(interaction, repo_url=f"{OWNER}/{NAME}", **extra)
        index.assert_awaited_once()
        _assert_index_target(index, interaction)
        # Bound against the real method's signature, as the remove test
        # does: a call it would reject (an unknown or duplicated argument)
        # fails here (round 43 review).
        import inspect
        args, kwargs = index.await_args
        bound = inspect.signature(rk.RepositoryKnowledge.index_repository).bind(
            None, *args, **kwargs).arguments
        assert bound["reclone"] is reclone
        # No indexing_mode given: none is forwarded, so the rebuild keeps the
        # row's current mode (docs_only included) (round 42 review).
        assert bound.get("indexing_mode") is None
