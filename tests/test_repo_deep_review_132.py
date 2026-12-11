"""PR #132 deep review: fixes for findings in code this PR introduced.

Covers:
- `/repo access` and `/repo audit` take a `discord.User`, so the direct
  message the global-row handoff sends administrators to can run them (a
  `discord.Member` parameter cannot be resolved outside a server)
- private reads use the owner's token (resolve_github_token), as indexing
  and search do; public rows stay anonymous
- an index rebuild that cannot read a checkout file fails and keeps the
  previous index instead of publishing one without that file
"""
from __future__ import annotations

import ast
import json
import pathlib
from unittest.mock import AsyncMock

import pytest

from app import tools
from tests import test_repo_visibility_review as _review
from tests.test_repo_visibility_review import (
    NAME,
    OWNER,
    _index_counts,
    _index_with,
    _insert_repo,
    _seed_index,
    URL,
)

# The shared fixtures, bound by assignment so pytest finds them here.
auth_db = _review.auth_db
knowledge = _review.knowledge
server_token = _review.server_token

_CLIENT = pathlib.Path(__file__).resolve().parents[1] / "app" / "discord_client.py"


def _user_annotation(func_name: str) -> str:
    tree = ast.parse(_CLIENT.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == func_name:
            for arg in node.args.args:
                if arg.arg == "user":
                    return ast.unparse(arg.annotation)
    raise AssertionError(f"{func_name} with a 'user' parameter not found")


class TestDirectMessageCommands:
    @pytest.mark.parametrize("func_name", ["repo_access_cmd", "repo_audit_cmd"])
    def test_user_parameter_resolves_in_a_direct_message(self, func_name):
        annotation = _user_annotation(func_name)
        assert "discord.Member" not in annotation
        assert "discord.User" in annotation


class TestReadTokenRouting:
    _RESTRICTED = {"is_private": True, "access_level": "private_full"}
    _PUBLIC = {"is_private": False, "access_level": "public"}

    def test_org_repo_uses_the_org_token(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN_CL", "cl-test-token")
        monkeypatch.setenv("GITHUB_TOKEN_PE", "pe-test-token")
        headers = tools._github_read_headers(self._RESTRICTED, "Chameleon-Labs-LLC", "x")
        assert headers["Authorization"] == "token cl-test-token"

    def test_personal_repo_uses_the_personal_token(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN_CL", "cl-test-token")
        monkeypatch.setenv("GITHUB_TOKEN_PE", "pe-test-token")
        headers = tools._github_read_headers(self._RESTRICTED, "someone", "x")
        assert headers["Authorization"] == "token pe-test-token"

    def test_plain_token_is_still_the_fallback(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", "plain-test-token")
        headers = tools._github_read_headers(self._RESTRICTED, "someone", "x")
        assert headers["Authorization"] == "token plain-test-token"

    def test_public_row_stays_anonymous(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN_PE", "pe-test-token")
        headers = tools._github_read_headers(self._PUBLIC, "someone", "x")
        assert "Authorization" not in headers


def _fail_reading(monkeypatch, name: str):
    real = pathlib.Path.read_text

    def read_text(self, *a, **kw):
        if self.name == name:
            raise OSError("simulated read failure")
        return real(self, *a, **kw)

    monkeypatch.setattr(pathlib.Path, "read_text", read_text)


class TestUnreadableFileKeepsTheIndex:
    def test_collector_raises_and_names_the_file(self, knowledge, tmp_path, monkeypatch):
        (tmp_path / "ok.py").write_text("def ok():\n    pass\n", encoding="utf-8")
        (tmp_path / "broken.py").write_text("def broken():\n    pass\n", encoding="utf-8")
        _fail_reading(monkeypatch, "broken.py")
        with pytest.raises(RuntimeError, match="broken.py"):
            knowledge._collect_files_and_symbols(tmp_path, "full")

    def test_collector_without_failures_returns_entries(self, knowledge, tmp_path):
        (tmp_path / "ok.py").write_text("def ok():\n    pass\n", encoding="utf-8")
        entries = knowledge._collect_files_and_symbols(tmp_path, "full")
        assert [e["path"] for e in entries] == ["ok.py"]

    async def test_rebuild_keeps_the_previous_index(self, auth_db, knowledge, server_token,
                                                    tmp_path, monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, access_level="private_full",
                                     metadata_json=json.dumps({"id": 7}))
        await _seed_index(auth_db, repo_id)
        before = await _index_counts(auth_db, repo_id)
        knowledge._reset_worktree = AsyncMock()
        checkout = tmp_path / "checkout"
        checkout.mkdir()
        (checkout / "broken.py").write_text("def broken():\n    pass\n", encoding="utf-8")
        _fail_reading(monkeypatch, "broken.py")

        with pytest.raises(RuntimeError, match="could not be read"):
            await _index_with(knowledge, checkout, {"private": True, "id": 7})

        assert await _index_counts(auth_db, repo_id) == before
