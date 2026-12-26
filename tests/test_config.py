import pytest

from app.config import AppConfig


def test_env_token_override(monkeypatch, tmp_path):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        """
discord:
  token: "file_token"
  guild_id: 1
  presence_role_filter: []
  board_channel_ids: []
app:
  db_path: "xyz.sqlite3"
  log_path: "x.log"
  theme:
    font_mono: "mono"
    base_bg: "#000"
    base_fg: "#fff"
    accent1: "#0ff"
    accent2: "#f0f"
        """,
        encoding="utf-8",
    )
    monkeypatch.setenv("DISCORD_TOKEN", "TEST_TOKEN")
    cfg = AppConfig.load(str(cfg_path))
    assert cfg.discord.token == "TEST_TOKEN"
    assert isinstance(cfg.discord.guild_id, int)


def test_load_from_custom_file(tmp_path):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        """
discord:
  token: "file_token"
  guild_id: 1
  presence_role_filter: [2]
  board_channel_ids: [3,4]
app:
  db_path: "xyz.sqlite3"
  log_path: "x.log"
  theme:
    font_mono: "mono"
    base_bg: "#000"
    base_fg: "#fff"
    accent1: "#0ff"
    accent2: "#f0f"
        """,
        encoding="utf-8",
    )
    cfg = AppConfig.load(str(cfg_path))
    assert cfg.discord.token == "file_token"
    assert cfg.app.db_path == "xyz.sqlite3"
    assert cfg.app.theme.font_mono == "mono"


def test_load_bot_bridge_and_ephemeral_mirror_settings(tmp_path):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        """
discord:
  token: "file_token"
  guild_id: 1
  presence_role_filter: []
  board_channel_ids: []
  access_role_id: 0
  chatting_role_id: 0
  private_category_id: 0
  welcome_channel_id: 0
  command_scope: "guild"
  ansi_key_name: "ansi"
  bot_command_bridge:
    enabled: true
    allowed_bot_ids: [111, 222]
    allowed_channel_ids: [333]
    allowed_requester_ids: [444, 555]
    require_mention: true
    allow_prefix_without_mention_for_allowed_bots: true
    prefix: "cmd"
    allowed_commands: ["ping", "help"]
  ephemeral_mirror:
    enabled: true
    allowed_bot_ids: [111]
    allowed_channel_ids: [444]
    allowed_commands: ["ping", "llm stats"]
app:
  db_path: "xyz.sqlite3"
  log_path: "x.log"
  theme:
    font_mono: "mono"
    base_bg: "#000"
    base_fg: "#fff"
    accent1: "#0ff"
    accent2: "#f0f"
llm:
  admin_user_ids: []
        """,
        encoding="utf-8",
    )
    cfg = AppConfig.load(str(cfg_path))
    assert cfg.discord.bot_command_bridge.enabled is True
    assert cfg.discord.bot_command_bridge.allowed_bot_ids == [111, 222]
    assert cfg.discord.bot_command_bridge.allowed_channel_ids == [333]
    assert cfg.discord.bot_command_bridge.allowed_requester_ids == [444, 555]
    assert cfg.discord.bot_command_bridge.require_mention is True
    assert cfg.discord.bot_command_bridge.allow_prefix_without_mention_for_allowed_bots is True
    assert cfg.discord.bot_command_bridge.prefix == "cmd"
    assert cfg.discord.bot_command_bridge.allowed_commands == ["ping", "help"]
    assert cfg.discord.ephemeral_mirror.enabled is True
    assert cfg.discord.ephemeral_mirror.allowed_bot_ids == [111]
    assert cfg.discord.ephemeral_mirror.allowed_channel_ids == [444]
    assert cfg.discord.ephemeral_mirror.allowed_commands == ["ping", "llm stats"]


def test_load_thread_on_address_defaults_when_absent(tmp_path):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        """
discord:
  token: "file_token"
  guild_id: 1
  presence_role_filter: []
  board_channel_ids: []
app:
  db_path: "xyz.sqlite3"
  log_path: "x.log"
  theme:
    font_mono: "mono"
    base_bg: "#000"
    base_fg: "#fff"
    accent1: "#0ff"
    accent2: "#f0f"
llm:
  admin_user_ids: []
        """,
        encoding="utf-8",
    )

    cfg = AppConfig.load(str(cfg_path))

    assert cfg.thread_on_address.enabled is False
    assert cfg.thread_on_address.channel_ids == []
    assert cfg.thread_on_address.category_ids == []
    assert cfg.thread_on_address.reply_in_parent_on_create is False


def test_context_intelligence_and_group_context_default_off_when_absent(tmp_path):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        """
discord:
  token: "file_token"
  guild_id: 1
  presence_role_filter: []
  board_channel_ids: []
app:
  db_path: "xyz.sqlite3"
  log_path: "x.log"
  theme:
    font_mono: "mono"
    base_bg: "#000"
    base_fg: "#fff"
    accent1: "#0ff"
    accent2: "#f0f"
llm:
  admin_user_ids: []
        """,
        encoding="utf-8",
    )

    cfg = AppConfig.load(str(cfg_path))

    assert cfg.llm.enable_context_intelligence is False
    assert cfg.llm.group_context_enabled is False


def test_context_intelligence_and_group_context_explicit_opt_in(tmp_path):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        """
discord:
  token: "file_token"
  guild_id: 1
  presence_role_filter: []
  board_channel_ids: []
app:
  db_path: "xyz.sqlite3"
  log_path: "x.log"
  theme:
    font_mono: "mono"
    base_bg: "#000"
    base_fg: "#fff"
    accent1: "#0ff"
    accent2: "#f0f"
llm:
  admin_user_ids: []
  enable_context_intelligence: true
  group_context_enabled: true
        """,
        encoding="utf-8",
    )

    cfg = AppConfig.load(str(cfg_path))

    assert cfg.llm.enable_context_intelligence is True
    assert cfg.llm.group_context_enabled is True


def test_load_thread_on_address_settings(tmp_path):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        """
discord:
  token: "file_token"
  guild_id: 1
  presence_role_filter: []
  board_channel_ids: []
app:
  db_path: "xyz.sqlite3"
  log_path: "x.log"
  theme:
    font_mono: "mono"
    base_bg: "#000"
    base_fg: "#fff"
    accent1: "#0ff"
    accent2: "#f0f"
llm:
  admin_user_ids: []
thread_on_address:
  enabled: true
  channel_ids: [123, 456]
  category_ids: [789]
  reply_in_parent_on_create: true
        """,
        encoding="utf-8",
    )

    cfg = AppConfig.load(str(cfg_path))

    assert cfg.thread_on_address.enabled is True
    assert cfg.thread_on_address.channel_ids == ["123", "456"]
    assert cfg.thread_on_address.category_ids == ["789"]
    assert cfg.thread_on_address.reply_in_parent_on_create is True


_MINIMAL = """
discord:
  token: "file_token"
  guild_id: 1
  presence_role_filter: []
  board_channel_ids: []
app:
  db_path: "xyz.sqlite3"
  log_path: "x.log"
  theme:
    font_mono: "mono"
    base_bg: "#000"
    base_fg: "#fff"
    accent1: "#0ff"
    accent2: "#f0f"
"""


def test_feedback_section_parsed(tmp_path):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        _MINIMAL
        + """
feedback:
  enabled: true
  ingest_url: "https://example.com/api/suggestions/ingest"
""",
        encoding="utf-8",
    )
    cfg = AppConfig.load(str(cfg_path))
    assert cfg.feedback is not None
    assert cfg.feedback.enabled is True
    assert cfg.feedback.ingest_url == "https://example.com/api/suggestions/ingest"


def test_feedback_absent_or_disabled_is_none(tmp_path):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(_MINIMAL, encoding="utf-8")
    assert AppConfig.load(str(cfg_path)).feedback is None

    cfg_path.write_text(_MINIMAL + "\nfeedback:\n  enabled: false\n", encoding="utf-8")
    assert AppConfig.load(str(cfg_path)).feedback is None


def test_decision_model_absent_is_none(tmp_path):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(_MINIMAL, encoding="utf-8")
    assert AppConfig.load(str(cfg_path)).decision_model is None


def test_decision_model_defaults(tmp_path):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(_MINIMAL + "\ndecision_model:\n  enabled: true\n", encoding="utf-8")
    dm = AppConfig.load(str(cfg_path)).decision_model
    assert dm is not None
    assert dm.enabled is True
    assert dm.provider == "jev"
    assert dm.model == "jev-latest"
    assert dm.timeout_s == 8


def test_feedback_model_defaults_to_registry(tmp_path):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(_MINIMAL, encoding="utf-8")
    cfg = AppConfig.load(str(cfg_path))
    assert isinstance(cfg.llm.feedback_model, str) and cfg.llm.feedback_model


def test_github_issues_visibility_defaults(tmp_path):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        _MINIMAL + "\ngithub_issues:\n  enabled: true\n  repo: o/r\n", encoding="utf-8"
    )
    gi = AppConfig.load(str(cfg_path)).github_issues
    assert gi is not None
    assert gi.public is False
    assert gi.private_repo == ""
    assert gi.public_max_probability == 0.2


def test_github_issues_public_without_private_repo_parsed_as_given(tmp_path):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        _MINIMAL + "\ngithub_issues:\n  enabled: true\n  repo: o/r\n  public: true\n"
        "  public_max_probability: 0.5\n",
        encoding="utf-8",
    )
    gi = AppConfig.load(str(cfg_path)).github_issues
    assert gi.public is True
    assert gi.private_repo == ""
    assert gi.public_max_probability == 0.5


@pytest.mark.parametrize("raw", ["true", "false", '"low"', "null", "[]", "low"])
def test_github_issues_bad_threshold_parses_to_nan(tmp_path, raw):
    import math

    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        _MINIMAL + "\ngithub_issues:\n  enabled: true\n  repo: o/r\n"
        f"  public_max_probability: {raw}\n",
        encoding="utf-8",
    )
    gi = AppConfig.load(str(cfg_path)).github_issues
    assert math.isnan(gi.public_max_probability)


@pytest.mark.parametrize("raw, expected", [("0.2", 0.2), ("1", 1.0), ("0.35", 0.35)])
def test_github_issues_numeric_threshold_parsed(tmp_path, raw, expected):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        _MINIMAL + "\ngithub_issues:\n  enabled: true\n  repo: o/r\n"
        f"  public_max_probability: {raw}\n",
        encoding="utf-8",
    )
    assert AppConfig.load(str(cfg_path)).github_issues.public_max_probability == expected


def test_github_issues_private_repo_parsed(tmp_path):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        _MINIMAL + "\ngithub_issues:\n  enabled: true\n  repo: o/pub\n  public: true\n"
        "  private_repo: o/priv\n",
        encoding="utf-8",
    )
    gi = AppConfig.load(str(cfg_path)).github_issues
    assert gi.private_repo == "o/priv"


# --- third council pass: raw types of private_repo and public ----------------


def _gi_with(tmp_path, extra: str):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        _MINIMAL + "\ngithub_issues:\n  enabled: true\n  repo: o/r\n" + extra, encoding="utf-8",
    )
    return AppConfig.load(str(cfg_path)).github_issues


@pytest.mark.parametrize("raw", ["false", "true", "0", "1", "[]", "{}", "[o/p]", "{a: b}", "1.5"])
def test_github_issues_non_string_private_repo_is_invalid(tmp_path, raw):
    gi = _gi_with(tmp_path, f"  private_repo: {raw}\n")
    assert gi.private_repo_invalid is True
    assert gi.private_repo == ""


@pytest.mark.parametrize("extra, value", [
    ("", ""),
    ("  private_repo: null\n", ""),
    ("  private_repo: ''\n", ""),
    ("  private_repo: '   '\n", "   "),
    ("  private_repo: o/p\n", "o/p"),
    ("  private_repo: 'not a repo'\n", "not a repo"),  # a string: validated later
])
def test_github_issues_string_or_absent_private_repo_is_kept(tmp_path, extra, value):
    gi = _gi_with(tmp_path, extra)
    assert gi.private_repo_invalid is False
    assert gi.private_repo == value


@pytest.mark.parametrize("raw", ['"false"', '"true"', "1", "0", '"yes"', "[]", "{}"])
def test_github_issues_non_bool_public_is_invalid(tmp_path, raw):
    gi = _gi_with(tmp_path, f"  public: {raw}\n")
    assert gi.public_invalid is True
    assert gi.public is False


@pytest.mark.parametrize("extra, value", [
    ("", False), ("  public: null\n", False), ("  public: false\n", False), ("  public: true\n", True),
])
def test_github_issues_bool_or_absent_public_is_kept(tmp_path, extra, value):
    gi = _gi_with(tmp_path, extra)
    assert gi.public_invalid is False
    assert gi.public is value


# --- adversarial pass (T): decision_model settings are parsed strictly ----------


@pytest.mark.parametrize("value", ['"yes"', "1", '"true"', "[true]"])
def test_decision_model_enabled_must_be_a_bool(tmp_path, caplog, value):
    import logging

    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(_MINIMAL + f"\ndecision_model:\n  enabled: {value}\n", encoding="utf-8")
    with caplog.at_level(logging.ERROR):
        assert AppConfig.load(str(cfg_path)).decision_model is None
    assert any("decision_model.enabled" in r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)


@pytest.mark.parametrize("value", ["0", "-3", ".inf", ".nan", '"fast"', "true", "[1]"])
def test_decision_model_bad_timeout_uses_the_default(tmp_path, caplog, value):
    import logging

    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        _MINIMAL + f"\ndecision_model:\n  enabled: true\n  timeout_s: {value}\n", encoding="utf-8",
    )
    with caplog.at_level(logging.ERROR):
        dm = AppConfig.load(str(cfg_path)).decision_model
    assert dm is not None and dm.timeout_s == 8.0
    assert any("timeout_s" in r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)


@pytest.mark.parametrize("value, expected", [("2", 2.0), ("2.5", 2.5)])
def test_decision_model_valid_timeout_is_kept(tmp_path, value, expected):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        _MINIMAL + f"\ndecision_model:\n  enabled: true\n  timeout_s: {value}\n", encoding="utf-8",
    )
    assert AppConfig.load(str(cfg_path)).decision_model.timeout_s == expected


def test_bridge_admin_mode_defaults_off(tmp_path):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(_MINIMAL, encoding="utf-8")
    bridge = AppConfig.load(str(cfg_path)).discord.bot_command_bridge
    assert bridge.allow_admin_commands is False
    assert bridge.admin_commands_bot_id == 0


@pytest.mark.parametrize("value,expected", [("true", True), ("false", False), ('"true"', False), ("1", False)])
def test_bridge_admin_mode_needs_a_real_true(tmp_path, value, expected):
    cfg_path = tmp_path / "cfg.yaml"
    text = _MINIMAL.replace(
        "  board_channel_ids: []\n",
        "  board_channel_ids: []\n  bot_command_bridge:\n"
        f"    allow_admin_commands: {value}\n    admin_commands_bot_id: \"123\"\n",
        1,
    )
    assert text != _MINIMAL
    cfg_path.write_text(text, encoding="utf-8")
    bridge = AppConfig.load(str(cfg_path)).discord.bot_command_bridge
    assert bridge.allow_admin_commands is expected
    assert bridge.admin_commands_bot_id == 123
