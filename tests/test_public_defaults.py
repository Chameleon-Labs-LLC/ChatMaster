"""Guards for the public release: no owner-specific defaults, no OAuth path.

ChatMaster is published as open source from a `git archive` snapshot
(Plans/2026-12-05-open-source-and-roadmap.md, 1b). These tests keep the code
neutral for self-hosters: deployment-specific values come from config or the
environment, never from defaults in the source.
"""

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.llm_auth as llm_auth
from app.config import AppConfig
from app.report_assets import get_bucket, upload_report_asset
from main import build_arg_parser

APP_DIR = Path(__file__).resolve().parent.parent / "app"

MINIMAL_CONFIG = (
    "discord:\n  token: x\n  guild_id: 1\n"
    "app:\n  theme: {font_mono: a, base_bg: b, base_fg: c, accent1: d, accent2: e}\n"
    "llm: {}\n"
)


def _load_minimal(tmp_path) -> AppConfig:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(MINIMAL_CONFIG, encoding="utf-8")
    return AppConfig.load(str(cfg_file))


class TestNoClaudeCodeOAuth:
    """The bot authenticates with API keys only, never as Claude Code."""

    @pytest.mark.parametrize(
        "name",
        [
            "ANTHROPIC_OAUTH_CLIENT_ID",
            "check_anthropic_oauth",
            "load_oauth_token",
            "initiate_oauth_flow_interactive",
        ],
    )
    def test_oauth_symbols_removed(self, name):
        assert not hasattr(llm_auth, name)

    def test_main_has_no_login_flag(self):
        with pytest.raises(SystemExit):
            build_arg_parser().parse_args(["--login"])

    def test_oauth_token_file_is_not_used(self, tmp_path, monkeypatch):
        token_dir = tmp_path / ".claude"
        token_dir.mkdir()
        (token_dir / "oauth_token.json").write_text('{"access_token": "x"}', encoding="utf-8")
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setattr(llm_auth, "GOOGLE_AUTH_AVAILABLE", False)

        is_auth, msg = llm_auth.check_anthropic_auth()

        assert is_auth is False
        assert "--login" not in msg
        assert "oauth" not in msg.lower()


class TestNeutralConfigDefaults:
    def test_anti_spam_alert_channel_unset_by_default(self, tmp_path):
        assert _load_minimal(tmp_path).anti_spam.alert_channel_id == 0

    def test_help_moderator_role_unset_by_default(self, tmp_path):
        assert _load_minimal(tmp_path).discord.help_moderator_role_id is None

    def test_dpo_email_empty_by_default(self, tmp_path):
        cfg_file = tmp_path / "config.yaml"
        cfg_file.write_text(MINIMAL_CONFIG + "compliance:\n  enabled: true\n", encoding="utf-8")
        cfg = AppConfig.load(str(cfg_file))
        assert cfg.compliance is not None
        assert cfg.compliance.privacy.dpo_email == ""


class TestDpoContact:
    """The DPO contact is shown only when an address is configured."""

    @staticmethod
    def _bot(dpo_email):
        from app.discord_client import BBSBot
        bot = BBSBot.__new__(BBSBot)
        privacy = SimpleNamespace(dpo_email=dpo_email)
        bot.cfg = SimpleNamespace(compliance=SimpleNamespace(privacy=privacy))
        return bot

    def test_unset_gives_empty(self):
        assert self._bot("")._dpo_email() == ""

    def test_configured_address_is_returned_trimmed(self):
        assert self._bot(" dpo@example.com ")._dpo_email() == "dpo@example.com"

    def test_no_compliance_section(self):
        from app.discord_client import BBSBot
        bot = BBSBot.__new__(BBSBot)
        bot.cfg = SimpleNamespace(compliance=None)
        assert bot._dpo_email() == ""


class TestReportAssetsBucket:
    def test_bucket_empty_when_env_unset(self, monkeypatch):
        monkeypatch.delenv("REPORT_ASSETS_BUCKET", raising=False)
        assert get_bucket() == ""

    def test_upload_without_bucket_reports_error(self, monkeypatch):
        monkeypatch.delenv("REPORT_ASSETS_BUCKET", raising=False)

        uri, err = asyncio.run(upload_report_asset(b"data", "shot.png", repo="o/r"))

        assert uri is None
        assert err is not None and "REPORT_ASSETS_BUCKET" in err


# Values that tie the source to one deployment. Patterns, not the literal
# values, so this file does not itself carry them.
_OWNER_SPECIFIC = {
    "personal email domain": re.compile(r"@lelandgreen\.com", re.I),
    "AWS account ID in a bucket name": re.compile(r"report-assets-\d{12}"),
    "Claude Code OAuth client": re.compile(r"oauth_token\.json|user:inference"),
}


@pytest.mark.parametrize("label", sorted(_OWNER_SPECIFIC))
def test_app_source_has_no_owner_specific_values(label):
    pattern = _OWNER_SPECIFIC[label]
    hits = [
        f"{path.relative_to(APP_DIR)}:{n}"
        for path in sorted(APP_DIR.rglob("*.py"))
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if pattern.search(line)
    ]
    assert hits == [], f"{label} found in: {hits}"
