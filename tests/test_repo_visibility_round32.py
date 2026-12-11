"""PR #132 review round 32: the metadata proof policy, identity-bound access,
symlink aliases, stale clone cleanup and identity-bound revocation.

Covers:
- a failed token lookup (401, 429, ...) gets no anonymous fallback: one call,
  the token's status, unverified; the heal treats 429 as transient
- a tokenless anonymous "public" needs a valid numeric GitHub id
- a symlink alias of a redacted file is redacted, and an alias of a hidden or
  ignored file is skipped
- _drop_unproven_clone keeps a checkout when the caller's row view is stale
- check_access denies a restricted row without a confirmed GitHub id, or with
  a pending identity cleanup, even with a grant
- revoke_repo_access with an expected GitHub id only deletes while the row
  still names that repository
"""
from __future__ import annotations

import json
import os
from unittest.mock import AsyncMock

import pytest

import app.repo_knowledge as rk
from tests import test_repo_visibility_review as _review
from tests.test_repo_visibility_review import (
    NAME,
    OWNER,
    URL,
    _grant_count,
    _insert_repo,
    _row,
    _scripted,
)

# The shared fixtures, bound by assignment so pytest finds them here.
auth_db = _review.auth_db
knowledge = _review.knowledge
no_token = _review.no_token
server_token = _review.server_token


async def _add_grant(storage, repo_id, user_id="42", level="full"):
    """A grant written directly, bypassing set_repo_access's own id checks."""
    async with storage.get_connection() as db:
        await db.execute(
            "INSERT INTO repo_access_control (repo_id, user_id, access_level, granted_by, granted_at) "
            "VALUES (?, ?, ?, 'mod', ?)",
            (repo_id, user_id, level, rk.now_iso()),
        )
        await db.commit()


# ===================================================================
# Token lookups that fail have no anonymous fallback
# ===================================================================


class TestNoAnonymousFallback:
    async def test_token_429_returns_429_without_anonymous_call(self, knowledge):
        fake, calls = _scripted([(None, 429), ({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        meta, status = await knowledge._fetch_repo_metadata_with_status(OWNER, NAME, "tok")
        assert status == 429
        assert meta["private"] is True and meta["visibility_verified"] is False
        assert len(calls) == 1 and calls[0]["Authorization"] == "token tok"

    async def test_heal_treats_token_429_as_transient(self, auth_db, knowledge, server_token):
        a = await _insert_repo(auth_db, "https://github.com/o/a", "o", "a")
        await _insert_repo(auth_db, "https://github.com/o/b", "o", "b")
        fake, calls = _scripted([(None, 429)])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        # The pass stops on the token's own 429 (no anonymous call replaced it)
        assert summary["stopped_on"] == 429
        assert len(calls) == 1 and "Authorization" in calls[0]
        assert summary.get("retry_later") == 1
        is_private, level, meta, _ = await _row(auth_db, a)
        assert (is_private, level) == (1, "private_filtered")
        assert meta["visibility_check_failed"]["status"] == 429
        assert meta["visibility_check_failed"]["definite"] is False

        # Not backed off: the next pass checks the row again.
        fake, calls = _scripted([(None, 429)])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["skipped_recent"] == 0 and len(calls) == 1

    async def test_refresh_after_token_401_never_asks_anonymously(
            self, auth_db, knowledge, server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        # The would-be anonymous reply is a perfect "public" answer
        fake, calls = _scripted([(None, 401), ({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        updated, status = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert status == 401
        assert len(calls) == 1 and "Authorization" in calls[0]
        assert updated.is_private is True
        is_private, level, meta, _ = await _row(auth_db, repo_id)
        assert (is_private, level) == (1, "private_filtered")
        assert meta["visibility_verified"] is False
        assert meta["visibility_check_failed"]["status"] == 401
        knowledge._get_commit_json.assert_not_called()


# ===================================================================
# Tokenless "public" needs a valid numeric id
# ===================================================================


class TestTokenlessNeedsId:
    @pytest.mark.parametrize("body", [
        {"private": False},
        {"private": False, "id": None},
        {"private": False, "id": "5"},
        {"private": False, "id": True},
        {"private": False, "id": 5.0},
    ])
    async def test_tokenless_public_without_valid_id_is_unverified(
            self, knowledge, no_token, body):
        fake, calls = _scripted([(body, 200)])
        knowledge._get_repo_json = fake
        meta, status = await knowledge._fetch_repo_metadata_with_status(OWNER, NAME)
        assert status == 200 and len(calls) == 1
        assert "Authorization" not in calls[0]
        assert meta["private"] is True and meta["visibility_verified"] is False
        assert "id" not in meta
        knowledge.cache.set_metadata.assert_not_awaited()

    async def test_tokenless_public_with_valid_id_is_verified_public(self, knowledge, no_token):
        fake, calls = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        meta, status = await knowledge._fetch_repo_metadata_with_status(OWNER, NAME)
        assert status == 200 and len(calls) == 1
        assert meta["private"] is False and meta["visibility_verified"] is True
        assert meta["id"] == 5
        knowledge.cache.set_metadata.assert_awaited_once()


# ===================================================================
# Symlink aliases follow the hidden / ignore / redaction rules
# ===================================================================


def _symlink(link, target):
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"symlinks unavailable on this platform: {e}")


class TestSymlinkAliases:
    def _checkout(self, tmp_path):
        clone = tmp_path / "checkout"
        clone.mkdir()
        (clone / ".chatmaster.yaml").write_text(
            "security:\n"
            "  ignore:\n"
            "    - \"ignored.py\"\n"
            "  redact:\n"
            "    - \"secrets.py\"\n",
            encoding="utf-8",
        )
        (clone / "secrets.py").write_text("API_KEY = 'hunter2'\ndef leak():\n    pass\n",
                                          encoding="utf-8")
        (clone / "ignored.py").write_text("def ignored():\n    pass\n", encoding="utf-8")
        (clone / ".hidden.py").write_text("def hidden():\n    pass\n", encoding="utf-8")
        (clone / "plain.py").write_text("def plain():\n    pass\n", encoding="utf-8")
        _symlink(clone / "alias_secret.py", clone / "secrets.py")
        _symlink(clone / "alias_ignored.py", clone / "ignored.py")
        _symlink(clone / "alias_hidden.py", clone / ".hidden.py")
        _symlink(clone / "alias_plain.py", clone / "plain.py")
        return clone

    def test_aliases_follow_the_target_rules(self, knowledge, tmp_path):
        clone = self._checkout(tmp_path)
        entries = {e["path"]: e for e in knowledge._collect_files_and_symbols(clone, "full")}

        # An alias of a redacted file is redacted, like the file itself
        assert entries["alias_secret.py"]["content_hash"] == "redacted"
        assert entries["alias_secret.py"]["symbols"] == []
        assert entries["secrets.py"]["content_hash"] == "redacted"
        # Aliases of an ignored or a hidden file are skipped, like the files
        assert "alias_ignored.py" not in entries and "ignored.py" not in entries
        assert "alias_hidden.py" not in entries and ".hidden.py" not in entries
        # Positive control: an alias of an ordinary file is indexed normally
        assert entries["alias_plain.py"]["content_hash"] != "redacted"
        assert [s["name"] for s in entries["alias_plain.py"]["symbols"]] == ["plain"]


# ===================================================================
# A stale caller keeps the clone
# ===================================================================


class TestDropUnprovenCloneStaleCaller:
    def _clone(self, tmp_path):
        clone = tmp_path / "clones" / OWNER / NAME
        clone.mkdir(parents=True)
        (clone / "f.py").write_text("x = 1\n", encoding="utf-8")
        return clone

    async def test_stale_caller_keeps_the_clone(self, knowledge, tmp_path):
        clone = self._clone(tmp_path)
        # HEAD is not the proven commit, so a current caller would delete it
        knowledge._get_commit_sha = AsyncMock(return_value="feedface" * 5)
        still_current = AsyncMock(return_value=False)
        await knowledge._drop_unproven_clone(OWNER, NAME, "deadbeef", still_current=still_current)
        still_current.assert_awaited_once()
        assert clone.exists() and (clone / "f.py").exists()
        knowledge._get_commit_sha.assert_not_called()

    async def test_current_caller_still_drops_an_unproven_clone(self, knowledge, tmp_path):
        clone = self._clone(tmp_path)
        knowledge._get_commit_sha = AsyncMock(return_value="feedface" * 5)
        still_current = AsyncMock(return_value=True)
        await knowledge._drop_unproven_clone(OWNER, NAME, "deadbeef", still_current=still_current)
        still_current.assert_awaited_once()
        assert not clone.exists()


# ===================================================================
# check_access needs a confirmed GitHub identity on restricted rows
# ===================================================================


class TestCheckAccessIdentity:
    async def _check(self, auth_db, knowledge, metadata):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                                     metadata_json=json.dumps(metadata))
        await _add_grant(auth_db, repo_id)
        info = await knowledge.get_repository_by_id(repo_id)
        return await knowledge.check_access(info, "42", "find foo", "search")

    @pytest.mark.parametrize("metadata", [
        {}, {"id": None}, {"id": "5"}, {"id": True}, {"visibility_verified": True},
    ])
    async def test_grant_without_a_valid_id_is_denied(self, auth_db, knowledge, metadata):
        allowed, reason, level = await self._check(auth_db, knowledge, metadata)
        assert allowed is False and level == "none"
        assert "GitHub identity is confirmed" in reason
        assert f"/repo index {OWNER}/{NAME}" in reason

    async def test_grant_with_pending_identity_cleanup_is_denied(self, auth_db, knowledge):
        allowed, reason, level = await self._check(
            auth_db, knowledge, {"id": 5, rk.IDENTITY_CLEANUP_PENDING_KEY: True})
        assert allowed is False and level == "none"
        assert "GitHub identity is confirmed" in reason

    async def test_grant_with_a_confirmed_id_is_allowed(self, auth_db, knowledge):
        allowed, _reason, level = await self._check(auth_db, knowledge, {"id": 5})
        assert allowed is True and level == "full"


# ===================================================================
# revoke_repo_access bound to the GitHub id the admin acted on
# ===================================================================


class TestRevokeExpectedId:
    async def _row_with_grant(self, auth_db, metadata):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps(metadata))
        await _add_grant(auth_db, repo_id)
        return repo_id

    async def test_matching_id_deletes_the_grant(self, auth_db):
        repo_id = await self._row_with_grant(auth_db, {"id": 5})
        assert await auth_db.revoke_repo_access(repo_id, "42", expected_github_id=5) is True
        assert await _grant_count(auth_db, repo_id) == 0

    async def test_changed_id_keeps_the_grant(self, auth_db):
        # The row was rebound to repository 6 after the admin looked it up as 5
        repo_id = await self._row_with_grant(auth_db, {"id": 6})
        assert await auth_db.revoke_repo_access(repo_id, "42", expected_github_id=5) is False
        assert await _grant_count(auth_db, repo_id) == 1

    async def test_none_matches_only_a_row_without_an_id(self, auth_db):
        idless = await self._row_with_grant(auth_db, {})
        assert await auth_db.revoke_repo_access(idless, "42", expected_github_id=None) is True
        assert await _grant_count(auth_db, idless) == 0

        bound = await _insert_repo(auth_db, "https://github.com/o/bound", "o", "bound",
                                   metadata_json=json.dumps({"id": 5}))
        await _add_grant(auth_db, bound)
        assert await auth_db.revoke_repo_access(bound, "42", expected_github_id=None) is False
        assert await _grant_count(auth_db, bound) == 1

    async def test_without_expected_id_revokes_as_before(self, auth_db):
        repo_id = await self._row_with_grant(auth_db, {"id": 6})
        assert await auth_db.revoke_repo_access(repo_id, "42") is True
        assert await _grant_count(auth_db, repo_id) == 0
