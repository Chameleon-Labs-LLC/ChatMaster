"""Tests for per-owner GitHub token selection and S3 report-asset storage."""

from typing import cast

import pytest

from app.github_issues import GitHubIssueClient, resolve_github_token
from app.repo_cache import RepoCacheManager
from app.repo_search import RepoSearchManager
from app.report_assets import build_asset_key, get_bucket, upload_report_asset


class TestResolveGithubToken:
    def test_org_repo_uses_cl_token(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN_CL", "cl-token")
        monkeypatch.setenv("GITHUB_TOKEN_PE", "pe-token")
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        assert resolve_github_token("Chameleon-Labs-LLC/ChatMaster") == "cl-token"

    def test_personal_repo_uses_pe_token(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN_CL", "cl-token")
        monkeypatch.setenv("GITHUB_TOKEN_PE", "pe-token")
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        assert resolve_github_token("lelandg/ImageAI") == "pe-token"

    def test_owner_match_is_case_insensitive(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN_CL", "cl-token")
        monkeypatch.delenv("GITHUB_TOKEN_PE", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        assert resolve_github_token("chameleon-labs-llc/x") == "cl-token"

    def test_falls_back_to_legacy_token(self, monkeypatch):
        monkeypatch.delenv("GITHUB_TOKEN_CL", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN_PE", raising=False)
        monkeypatch.setenv("GITHUB_TOKEN", "legacy")
        assert resolve_github_token("lelandg/ImageAI") == "legacy"
        assert resolve_github_token("Chameleon-Labs-LLC/ChatMaster") == "legacy"

    def test_no_repo_uses_legacy(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", "legacy")
        monkeypatch.setenv("GITHUB_TOKEN_PE", "pe-token")
        assert resolve_github_token(None) == "legacy"
        assert resolve_github_token("") == "legacy"

    def test_no_tokens_returns_none(self, monkeypatch):
        for var in ("GITHUB_TOKEN", "GITHUB_TOKEN_CL", "GITHUB_TOKEN_PE"):
            monkeypatch.delenv(var, raising=False)
        assert resolve_github_token("lelandg/ImageAI") is None

    def test_client_picks_owner_token(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN_CL", "cl-token")
        monkeypatch.setenv("GITHUB_TOKEN_PE", "pe-token")
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        assert GitHubIssueClient(repo="Chameleon-Labs-LLC/ChatMaster").token == "cl-token"
        assert GitHubIssueClient(repo="lelandg/ImageAI").token == "pe-token"

    def test_explicit_token_wins(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN_PE", "pe-token")
        assert GitHubIssueClient(repo="lelandg/ImageAI", token="explicit").token == "explicit"


class TestReportAssets:
    def test_bucket_env_override(self, monkeypatch):
        monkeypatch.setenv("REPORT_ASSETS_BUCKET", "my-bucket")
        assert get_bucket() == "my-bucket"

    def test_key_includes_owner_repo_and_filename(self):
        key = build_asset_key("Chameleon-Labs-LLC/ChatMaster", "shot 1.png")
        assert key.startswith("reports/chameleon-labs-llc/chatmaster/")
        assert key.endswith("_shot_1.png")

    def test_key_sanitizes_hostile_filename(self):
        key = build_asset_key("lelandg/ImageAI", "../../etc/passwd")
        assert ".." not in key
        assert key.startswith("reports/lelandg/imageai/")

    def test_key_without_repo(self):
        key = build_asset_key(None, "log.txt")
        assert key.startswith("reports/unrouted/")

    @pytest.mark.asyncio
    async def test_upload_returns_uri(self, monkeypatch):
        monkeypatch.setenv("REPORT_ASSETS_BUCKET", "test-bucket")
        captured = {}

        class FakeS3:
            def put_object(self, **kwargs):
                captured.update(kwargs)

        class FakeBoto3:
            @staticmethod
            def client(name):
                return FakeS3()

        import sys
        monkeypatch.setitem(sys.modules, "boto3", FakeBoto3)
        uri, err = await upload_report_asset(b"data", "a.png", repo="lelandg/ImageAI")
        assert err is None
        assert uri.startswith("s3://test-bucket/reports/lelandg/imageai/")
        assert captured["Bucket"] == "test-bucket"
        assert captured["Body"] == b"data"
        assert captured["ContentType"] == "image/png"

    @pytest.mark.asyncio
    async def test_upload_error_returns_message(self, monkeypatch):
        monkeypatch.setenv("REPORT_ASSETS_BUCKET", "test-bucket")

        class FakeBoto3:
            @staticmethod
            def client(name):
                raise RuntimeError("no creds")

        import sys
        monkeypatch.setitem(sys.modules, "boto3", FakeBoto3)
        uri, err = await upload_report_asset(b"data", "a.png", repo=None)
        assert uri is None
        assert "no creds" in err


class TestRepoSearchTokenPrecedence:
    """Code search must prefer per-owner tokens over the legacy classic PAT.

    Regression guard: RepoSearchManager used to capture GITHUB_TOKEN in its
    constructor, and tools.py passed it in explicitly. Either one shadows the
    fine-grained per-owner tokens, so once the classic PAT is revoked but its
    env var is still set, code search keeps sending the dead token instead of
    falling through to GITHUB_TOKEN_CL / GITHUB_TOKEN_PE.
    """

    def test_legacy_env_is_not_captured_in_constructor(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", "legacy-revoked")
        mgr = RepoSearchManager(cache_manager=cast(RepoCacheManager, None))
        assert mgr.github_token is None

    def test_explicit_token_override_is_preserved(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", "legacy-revoked")
        mgr = RepoSearchManager(cache_manager=cast(RepoCacheManager, None), github_token="explicit")
        assert mgr.github_token == "explicit"

    def test_effective_token_prefers_per_owner(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", "legacy-revoked")
        monkeypatch.setenv("GITHUB_TOKEN_PE", "pe-token")
        monkeypatch.setenv("GITHUB_TOKEN_CL", "cl-token")
        mgr = RepoSearchManager(cache_manager=cast(RepoCacheManager, None))
        # Mirrors the resolution both search paths perform per request.
        assert (mgr.github_token or resolve_github_token("lelandg/ImageAI")) == "pe-token"
        assert (
            mgr.github_token or resolve_github_token("Chameleon-Labs-LLC/ChatMaster")
        ) == "cl-token"

    def test_search_tool_does_not_inject_legacy_token(self):
        """tools.py must construct the manager without an explicit token."""
        import inspect

        from app import tools

        src = inspect.getsource(tools.search_repository)
        assert "RepoSearchManager(cache)" in src
        assert 'os.getenv("GITHUB_TOKEN")' not in src
