from app.command_validator import AVAILABLE_COMMANDS, MODERATOR_COMMANDS


def test_antispam_commands_registered():
    for name in ("antispam status", "antispam enabled", "antispam channel"):
        assert name in AVAILABLE_COMMANDS, f"{name} missing from AVAILABLE_COMMANDS"
        assert name in MODERATOR_COMMANDS, f"{name} missing from MODERATOR_COMMANDS"
