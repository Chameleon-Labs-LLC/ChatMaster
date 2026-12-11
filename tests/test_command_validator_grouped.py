"""Tests for grouped-command handling and registry sync in command_validator."""
from app.command_validator import (
    ADMIN_COMMANDS,
    AVAILABLE_COMMANDS,
    MODERATOR_COMMANDS,
    USER_COMMANDS,
    filter_hallucinated_commands,
)


class TestGroupedCommandFiltering:
    """Grouped slash commands must not be stripped as hallucinations (P2-4)."""

    def test_grouped_commands_are_preserved(self):
        content = "Try /llm stats, /privacy info, /memory list, and /poll create."
        filtered = filter_hallucinated_commands(content)
        assert "/llm stats" in filtered
        assert "/privacy info" in filtered
        assert "/memory list" in filtered
        assert "/poll create" in filtered

    def test_grouped_command_at_start_of_line(self):
        filtered = filter_hallucinated_commands("/llm stats shows your usage")
        assert filtered.startswith("/llm stats")

    def test_valid_root_followed_by_plain_word_is_preserved(self):
        content = "Run /help me if you get stuck."
        filtered = filter_hallucinated_commands(content)
        assert "/help me" in filtered

    def test_invalid_root_with_subcommand_is_neutralized(self):
        content = "Use /fakegroup stats to see numbers."
        filtered = filter_hallucinated_commands(content)
        assert "/fakegroup" not in filtered
        assert "fakegroup stats" in filtered

    def test_invalid_subcommand_of_grouped_root_is_neutralized(self):
        content = "Use /llm bogus to do things."
        filtered = filter_hallucinated_commands(content)
        assert "/llm" not in filtered

    def test_invalid_single_command_still_neutralized(self):
        filtered = filter_hallucinated_commands("Use /fakecommand now.")
        assert "/fakecommand" not in filtered
        assert "fakecommand" in filtered

    def test_backtick_commands_untouched(self):
        content = "See `llm bogus` for details."
        assert filter_hallucinated_commands(content) == content

    def test_urls_untouched(self):
        content = "Docs at https://docs.chameleonlabs.ai/llm stats page."
        filtered = filter_hallucinated_commands(content)
        assert "https://docs.chameleonlabs.ai/llm" in filtered


class TestRegistrySync:
    """Live-registered commands must exist in the validator registries (P2-5)."""

    def test_new_commands_in_available(self):
        for cmd in (
            "context",
            "relay",
            "llm reset",
            "semantic status",
            "semantic reindex",
            "semantic toggle",
        ):
            assert cmd in AVAILABLE_COMMANDS, f"{cmd} missing from AVAILABLE_COMMANDS"

    def test_user_level_commands_in_user_set(self):
        assert "context" in USER_COMMANDS
        assert "llm reset" in USER_COMMANDS

    def test_admin_only_commands_not_in_user_or_mod_sets(self):
        for cmd in ("relay", "semantic status", "semantic reindex", "semantic toggle"):
            assert cmd not in USER_COMMANDS
            assert cmd not in MODERATOR_COMMANDS

    def test_set_invariants(self):
        assert USER_COMMANDS.issubset(AVAILABLE_COMMANDS)
        assert MODERATOR_COMMANDS.issubset(AVAILABLE_COMMANDS)
        assert USER_COMMANDS.issubset(MODERATOR_COMMANDS)
        assert ADMIN_COMMANDS == AVAILABLE_COMMANDS

    def test_new_commands_filter_cleanly(self):
        content = "Use /context or /llm reset, admins can run /semantic status and /relay."
        filtered = filter_hallucinated_commands(content)
        assert "/context" in filtered
        assert "/llm reset" in filtered
        assert "/semantic status" in filtered
        assert "/relay" in filtered


def test_feedback_and_suggest_commands_registered():
    from app.command_validator import AVAILABLE_COMMANDS, USER_COMMANDS

    for name in ("feedback", "suggest", "report suggest"):
        assert name in AVAILABLE_COMMANDS, name
        assert name in USER_COMMANDS, name
