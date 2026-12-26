from app.config import AppConfig, AntiSpamSettings


def test_anti_spam_defaults_when_absent(tmp_path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "discord:\n  token: x\n  guild_id: 1\n"
        "app:\n  theme: {font_mono: a, base_bg: b, base_fg: c, accent1: d, accent2: e}\n"
        "llm: {}\n",
        encoding="utf-8",
    )
    cfg = AppConfig.load(str(cfg_file))
    assert isinstance(cfg.anti_spam, AntiSpamSettings)
    assert cfg.anti_spam.enabled is True
    assert cfg.anti_spam.window_seconds == 1
    assert cfg.anti_spam.cross_channel_min_channels == 3
    assert cfg.anti_spam.single_channel_min_messages == 5
    assert cfg.anti_spam.similarity_threshold == 0.9
    assert cfg.anti_spam.timeout_days == 7
    assert cfg.anti_spam.ban_delete_history_days == 7
    assert cfg.anti_spam.alert_channel_id == 0
    assert cfg.anti_spam.trusted_bot_ids == []


def test_anti_spam_overrides(tmp_path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "discord:\n  token: x\n  guild_id: 1\n"
        "app:\n  theme: {font_mono: a, base_bg: b, base_fg: c, accent1: d, accent2: e}\n"
        "llm: {}\n"
        "anti_spam:\n"
        "  enabled: false\n"
        "  window_seconds: 2\n"
        "  cross_channel_min_channels: 4\n"
        "  alert_channel_id: 999\n"
        "  trusted_bot_ids: [111, 222]\n",
        encoding="utf-8",
    )
    cfg = AppConfig.load(str(cfg_file))
    assert cfg.anti_spam.enabled is False
    assert cfg.anti_spam.window_seconds == 2
    assert cfg.anti_spam.cross_channel_min_channels == 4
    assert cfg.anti_spam.alert_channel_id == 999
    assert cfg.anti_spam.trusted_bot_ids == [111, 222]


import pytest


@pytest.mark.parametrize("raw,expected_channel,expected_role", [
    ('""', 0, None),
    ('" "', 0, None),
    ("0", 0, None),
    ('"0"', 0, None),
    ("null", 0, None),
    ('" 123 "', 123, 123),
    ("456", 456, 456),
])
def test_blank_and_zero_ids_mean_none(tmp_path, raw, expected_channel, expected_role):
    """Ops #147: a whitespace-only id used to stop startup, and a quoted "0"
    role id became 0 instead of None."""
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        f"discord:\n  token: x\n  guild_id: 1\n  help_moderator_role_id: {raw}\n"
        "app:\n  theme: {font_mono: a, base_bg: b, base_fg: c, accent1: d, accent2: e}\n"
        "llm: {}\n"
        f"anti_spam:\n  alert_channel_id: {raw}\n",
        encoding="utf-8",
    )
    cfg = AppConfig.load(str(cfg_file))
    assert cfg.anti_spam.alert_channel_id == expected_channel
    assert cfg.discord.help_moderator_role_id == expected_role


def test_a_non_numeric_id_still_fails_loudly(tmp_path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "discord:\n  token: x\n  guild_id: 1\n"
        "app:\n  theme: {font_mono: a, base_bg: b, base_fg: c, accent1: d, accent2: e}\n"
        "llm: {}\n"
        "anti_spam:\n  alert_channel_id: mod-alerts\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        AppConfig.load(str(cfg_file))


def test_blank_discord_ids_do_not_stop_startup(tmp_path):
    """Every single Discord id in the discord section reads blank as none."""
    from app.config import _optional_id

    for blank in (None, "", "   ", 0, "0"):
        assert _optional_id(blank) == 0
    assert _optional_id(" 123 ") == 123
    with pytest.raises(ValueError):
        _optional_id("abc")


def _load(tmp_path, extra=""):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "discord:\n  token: x\n  guild_id: 1\n"
        "app:\n  theme: {font_mono: a, base_bg: b, base_fg: c, accent1: d, accent2: e}\n"
        "llm: {}\n" + extra,
        encoding="utf-8",
    )
    return AppConfig.load(str(cfg_file))


def test_suspicious_posters_defaults(tmp_path):
    cfg = _load(tmp_path)
    assert cfg.anti_spam.suspicious_enabled is True
    assert cfg.anti_spam.suspicious_calls_per_hour == 60


def test_suspicious_posters_overrides(tmp_path):
    cfg = _load(tmp_path, "anti_spam:\n  suspicious_posters:\n    enabled: false\n"
                          "    calls_per_hour: 0\n")
    assert cfg.anti_spam.suspicious_enabled is False
    assert cfg.anti_spam.suspicious_calls_per_hour == 0


def test_suspicious_posters_invalid_values(tmp_path, caplog):
    cfg = _load(tmp_path, "anti_spam:\n  suspicious_posters:\n    enabled: \"yes\"\n"
                          "    calls_per_hour: -5\n")
    assert cfg.anti_spam.suspicious_enabled is False
    assert cfg.anti_spam.suspicious_calls_per_hour == 60
    assert "suspicious_posters.enabled" in caplog.text
    assert "suspicious_posters.calls_per_hour" in caplog.text


@pytest.mark.parametrize("value", ["[1, 2]", "false", "0", '""', "[]", '"off"', "true"])
def test_suspicious_posters_not_a_mapping_turns_the_checks_off(tmp_path, caplog, value):
    """Any non-mapping value fails closed with an ERROR, so writing
    "suspicious_posters: false" never leaves the checks on (PR council)."""
    cfg = _load(tmp_path, f"anti_spam:\n  suspicious_posters: {value}\n")
    assert cfg.anti_spam.suspicious_enabled is False
    assert cfg.anti_spam.suspicious_calls_per_hour == 60
    assert "not a mapping" in caplog.text


@pytest.mark.parametrize("value", ["", "null", "{}"])
def test_suspicious_posters_empty_keeps_the_defaults(tmp_path, caplog, value):
    cfg = _load(tmp_path, f"anti_spam:\n  suspicious_posters: {value}\n")
    assert cfg.anti_spam.suspicious_enabled is True
    assert cfg.anti_spam.suspicious_calls_per_hour == 60
    assert "not a mapping" not in caplog.text
